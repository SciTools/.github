"""Unit tests for update_project.py. Run: python3 -m unittest erbregnorie/test_update_project.py"""

import os
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import update_project as up  # noqa: E402
from update_project import OpenItem, ProjectItem  # noqa: E402


STATUS_OPTIONS = [
    "Backlog", "Prioritised Backlog", "In Progress", "Waiting for Review",
    "In Review", "Blocked", "Done",
]


def make_fields(status_options=STATUS_OPTIONS):
    return [
        {"id": "field-status", "name": "Status",
         "options": [{"id": f"opt-{n}", "name": n} for n in status_options]},
        {"id": "field-scheduling", "name": "Scheduling",
         "options": [{"id": "opt-Scheduled", "name": "Scheduled"}]},
        # Non single-select fields come back as empty objects.
        {},
    ]


def content_id(repo, kind, number):
    return f"{repo}-{kind}-{number}"


def project_node(item_id, content=None, status=None, scheduling=None):
    node = {
        "id": item_id,
        "content": None,
        "status": {"name": status} if status else None,
        "scheduling": {"name": scheduling} if scheduling else None,
    }
    if content:
        repo, kind, number = content
        node["content"] = {
            "__typename": "PullRequest" if kind == "PR" else "Issue",
            "id": content_id(repo, kind, number),
            "number": number,
            "repository": {"name": repo},
        }
    return node


def page(nodes, has_next=False, cursor=None):
    return {"nodes": nodes,
            "pageInfo": {"hasNextPage": has_next, "endCursor": cursor}}


class FakeGitHub:
    """Stands in for the GraphQL runner, routing on the operation name."""

    def __init__(self, repos=(), open_items=None, project_items=(),
                 fields=None, fail_repos=(), rate_limit_after=None):
        self.repos = list(repos)
        self.open_items = open_items or {}
        self.project_items = list(project_items)
        self.fields = make_fields() if fields is None else fields
        self.fail_repos = set(fail_repos)
        self.rate_limit_after = rate_limit_after
        self.calls = []

    def ops(self, name):
        return [v for op, v in self.calls if op == name]

    @property
    def mutation_count(self):
        return len(self.ops("AddItem")) + len(self.ops("SetStatus"))

    def __call__(self, query, variables):
        op = re.search(r"(?:query|mutation)\s+(\w+)", query).group(1)
        self.calls.append((op, dict(variables)))
        if op in ("AddItem", "SetStatus") and self.rate_limit_after is not None:
            if self.mutation_count > self.rate_limit_after:
                raise up.RateLimitedError("secondary rate limit")
        return getattr(self, "_" + op)(variables)

    def _Project(self, v):
        return {"organization": {"projectV2": {
            "id": "PVT_x", "fields": {"nodes": self.fields}}}}

    def _Repos(self, v):
        nodes = [{"name": n, "isArchived": a} for n, a in self.repos]
        return {"organization": {"repositories": page(nodes)}}

    def _items(self, v, kind, key):
        if v["repo"] in self.fail_repos:
            raise up.GraphQLError("Resource not accessible by integration")
        nodes = [
            {"id": content_id(v["repo"], k, n), "number": n}
            for k, n in self.open_items.get(v["repo"], []) if k == kind
        ]
        return {"repository": {key: page(nodes)}}

    def _Issues(self, v):
        return self._items(v, "Issue", "issues")

    def _PullRequests(self, v):
        return self._items(v, "PR", "pullRequests")

    def _ProjectItems(self, v):
        return {"node": {"items": page(self.project_items)}}

    def _AddItem(self, v):
        return {"addProjectV2ItemById": {"item": {"id": "new-" + v["content"]}}}

    def _SetStatus(self, v):
        return {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": v["item"]}}}


class TestCheckResponse(unittest.TestCase):
    def test_check_response_returns_data(self):
        self.assertEqual(up.check_response({"data": {"a": 1}}), {"a": 1})

    def test_check_response_raises_graphql_error(self):
        with self.assertRaisesRegex(up.GraphQLError, "Could not resolve"):
            up.check_response({"data": None, "errors": [
                {"message": "Could not resolve to a Repository"}]})

    def test_check_response_detects_rate_limit(self):
        primary = {"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]}
        secondary = {"errors": [{"status": 403, "message": "HTTP Error 403: Forbidden",
                                 "body": "You have exceeded a secondary rate limit"}]}
        for response in (primary, secondary):
            with self.assertRaises(up.RateLimitedError):
                up.check_response(response)

    def test_check_response_permission_403_is_not_rate_limit(self):
        response = {"errors": [{"status": 403, "message": "HTTP Error 403: Forbidden",
                                "body": "Resource not accessible by integration"}]}
        with self.assertRaises(up.GraphQLError) as ctx:
            up.check_response(response)
        self.assertNotIsInstance(ctx.exception, up.RateLimitedError)

    def test_runner_retries_transient_errors(self):
        responses = [
            {"data": None, "errors": [{"status": 502, "message": "Bad Gateway"}]},
            {"data": {"ok": True}},
        ]
        endpoint = mock.Mock(side_effect=responses)
        run = up.make_runner("token", endpoint=endpoint, retry_pause=0)
        self.assertEqual(run("query Q { x }", {}), {"ok": True})
        self.assertEqual(endpoint.call_count, 2)


class TestHelpers(unittest.TestCase):
    def test_paginate_follows_cursors(self):
        pages = [
            {"a": {"b": page([1, 2], has_next=True, cursor="c1")}},
            {"a": {"b": page([3])}},
        ]
        run = mock.Mock(side_effect=pages)
        self.assertEqual(list(up.paginate(run, "q", {"x": 1}, ("a", "b"))), [1, 2, 3])
        self.assertEqual(run.call_args_list[0].args[1], {"x": 1, "cursor": None})
        self.assertEqual(run.call_args_list[1].args[1], {"x": 1, "cursor": "c1"})

    def test_label_formats(self):
        self.assertEqual(up.label(OpenItem("id", "iris", "Issue", 123)), "[iris] Issue #123")
        self.assertEqual(up.label(OpenItem("id", "cartopy", "PR", 7)), "[cartopy] PR #7")

    def test_resolve_project_missing_option_raises(self):
        run = FakeGitHub(fields=make_fields(["Backlog", "Done"]))
        with self.assertRaisesRegex(ValueError, "Prioritised Backlog"):
            up.resolve_project(run, "SciTools", 63)

    def test_resolve_project_missing_scheduling_raises(self):
        run = FakeGitHub(fields=make_fields()[:1])
        with self.assertRaisesRegex(ValueError, "Scheduling"):
            up.resolve_project(run, "SciTools", 63)

    def test_resolve_project_missing_status_field_raises(self):
        run = FakeGitHub(fields=[{}])
        with self.assertRaisesRegex(ValueError, "Status"):
            up.resolve_project(run, "SciTools", 63)

    def test_fetch_repo_names_skips_archived(self):
        run = FakeGitHub(repos=[("iris", False), ("old", True), ("cartopy", False)])
        self.assertEqual(up.fetch_repo_names(run, "SciTools"), ["iris", "cartopy"])

    def test_fetch_project_items_parses_content_and_fields(self):
        run = FakeGitHub(project_items=[
            project_node("i1", ("iris", "PR", 4), "Backlog", "Scheduled"),
            project_node("i2"),
        ])
        self.assertEqual(up.fetch_project_items(run, "PVT_x"), [
            ProjectItem("i1", OpenItem("iris-PR-4", "iris", "PR", 4), "Backlog", "Scheduled"),
            ProjectItem("i2", None, None, None),
        ])

    def test_plan_sync_only_prioritises_from_backlog_or_unset(self):
        existing = OpenItem("c1", "iris", "Issue", 1)
        new = OpenItem("c2", "iris", "Issue", 2)
        project_items = [
            ProjectItem("p1", existing, "Backlog", "Scheduled"),
            ProjectItem("p2", None, None, "Scheduled"),
            ProjectItem("p3", None, "In Progress", "Scheduled"),
            ProjectItem("p4", None, "Prioritised Backlog", "Scheduled"),
            ProjectItem("p5", None, "Backlog", None),
        ]
        to_add, _, to_prioritise = up.plan_sync([existing, new], project_items)
        self.assertEqual(to_add, [new])
        self.assertEqual([p.item_id for p in to_prioritise], ["p1", "p2"])

    def test_plan_sync_repairs_open_items_left_without_status(self):
        # E.g. a previous run was rate limited between AddItem and SetStatus.
        open_item = OpenItem("c1", "iris", "Issue", 1)
        closed_item = OpenItem("c9", "iris", "Issue", 9)
        project_items = [
            ProjectItem("p1", open_item, None, None),
            ProjectItem("p2", closed_item, None, None),
            ProjectItem("p3", open_item, None, "Scheduled"),
            ProjectItem("p4", None, None, None),
        ]
        _, to_backlog, _ = up.plan_sync([open_item], project_items)
        self.assertEqual([p.item_id for p in to_backlog], ["p1"])


class TestSync(unittest.TestCase):
    def test_sync_adds_new_items_to_backlog(self):
        run = FakeGitHub(
            repos=[("iris", False)],
            open_items={"iris": [("Issue", 1), ("PR", 2)]},
            project_items=[project_node("p1", ("iris", "Issue", 1), "Backlog")],
        )
        result = up.sync(run, pause=0)
        self.assertEqual((result.added, result.skipped, result.errors), (1, 1, 0))
        self.assertEqual([v["content"] for v in run.ops("AddItem")], ["iris-PR-2"])
        self.assertEqual(run.ops("SetStatus"), [{
            "project": "PVT_x", "item": "new-iris-PR-2",
            "field": "field-status", "option": "opt-Backlog"}])

    def test_sync_prioritises_scheduled_backlog_items(self):
        run = FakeGitHub(project_items=[
            project_node("p1", ("iris", "Issue", 1), "Backlog", "Scheduled"),
            project_node("p2", ("iris", "Issue", 2), "In Review", "Scheduled"),
        ])
        result = up.sync(run, pause=0)
        self.assertEqual(result.prioritised, 1)
        self.assertEqual(run.ops("SetStatus"), [{
            "project": "PVT_x", "item": "p1",
            "field": "field-status", "option": "opt-Prioritised Backlog"}])

    def test_sync_sets_backlog_on_items_left_without_status(self):
        run = FakeGitHub(
            repos=[("iris", False)],
            open_items={"iris": [("Issue", 1)]},
            project_items=[project_node("p1", ("iris", "Issue", 1))],
        )
        result = up.sync(run, pause=0)
        self.assertEqual((result.repaired, result.added, result.skipped), (1, 0, 1))
        self.assertEqual(run.ops("SetStatus"), [{
            "project": "PVT_x", "item": "p1",
            "field": "field-status", "option": "opt-Backlog"}])

    def test_sync_dry_run_makes_no_mutations(self):
        run = FakeGitHub(
            repos=[("iris", False)],
            open_items={"iris": [("Issue", 1)]},
            project_items=[project_node("p1", ("iris", "Issue", 9), "Backlog", "Scheduled")],
        )
        result = up.sync(run, dry_run=True, pause=0)
        self.assertEqual((result.added, result.prioritised), (1, 1))
        self.assertEqual(run.mutation_count, 0)

    def test_sync_continues_after_repo_failure(self):
        run = FakeGitHub(
            repos=[("broken", False), ("iris", False)],
            open_items={"iris": [("Issue", 1)]},
            fail_repos={"broken"},
        )
        result = up.sync(run, pause=0)
        self.assertEqual((result.added, result.errors), (1, 1))

    def test_sync_stops_mutations_when_rate_limited(self):
        run = FakeGitHub(
            repos=[("iris", False)],
            open_items={"iris": [("Issue", 1), ("Issue", 2), ("Issue", 3)]},
            rate_limit_after=2,
        )
        result = up.sync(run, pause=0)
        self.assertTrue(result.rate_limited)
        self.assertEqual((result.added, result.errors), (1, 0))
        self.assertEqual(run.mutation_count, 3)


class TestMain(unittest.TestCase):
    def test_main_returns_1_and_writes_summary_on_errors(self):
        run = FakeGitHub(repos=[("broken", False)], fail_repos={"broken"})
        with tempfile.TemporaryDirectory() as tmp:
            summary = os.path.join(tmp, "summary.md")
            with mock.patch.object(up, "make_runner", return_value=run), \
                    mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary}):
                self.assertEqual(up.main(["--bearer_token", "x"]), 1)
            with open(summary) as f:
                self.assertIn("Errors: 1", f.read())

    def test_main_returns_1_when_board_misconfigured(self):
        run = FakeGitHub(fields=[{}])
        with mock.patch.object(up, "make_runner", return_value=run):
            self.assertEqual(up.main(["--bearer_token", "x"]), 1)
        self.assertEqual(run.mutation_count, 0)


if __name__ == "__main__":
    unittest.main()
