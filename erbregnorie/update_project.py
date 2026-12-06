#!/usr/bin/env python3
"""
Populate the Erbregnorie GitHub project (SciTools project 63) with every open
issue and pull request from every (non-archived) SciTools repository.

- New items are added with Status = Backlog. Items already on the board are
  otherwise left alone - the board is curated by hand.
- The one exception: an item whose Scheduling field is "Scheduled" and whose
  Status is Backlog (or unset) is moved to Prioritised Backlog.

All GitHub access goes through a single `run(query, variables) -> data`
callable, so the logic can be tested without network access.
"""

from __future__ import annotations

from argparse import ArgumentParser
from dataclasses import dataclass
import logging
import os
import sys
import time
from typing import Callable, Iterator, Optional

ORG = "SciTools"
# The last part of the project URL: https://github.com/orgs/SciTools/projects/63
PROJECT_NUMBER = 63
STATUS_FIELD = "Status"
BACKLOG = "Backlog"
PRIORITISED_BACKLOG = "Prioritised Backlog"
SCHEDULING_FIELD = "Scheduling"
SCHEDULED = "Scheduled"

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"

Runner = Callable[[str, dict], dict]


class GraphQLError(RuntimeError):
    pass


class RateLimitedError(GraphQLError):
    pass


@dataclass(frozen=True)
class OpenItem:
    content_id: str
    repo: str
    kind: str  # "Issue" or "PR"
    number: int


@dataclass(frozen=True)
class ProjectItem:
    item_id: str
    content: Optional[OpenItem]
    status: Optional[str]
    scheduling: Optional[str]


@dataclass(frozen=True)
class Project:
    id: str
    status_field_id: str
    status_options: dict


@dataclass
class SyncResult:
    added: int = 0
    skipped: int = 0
    prioritised: int = 0
    repaired: int = 0
    errors: int = 0
    rate_limited: bool = False


###############################################################################
# GraphQL plumbing.


def _is_rate_limit(error: dict) -> bool:
    if error.get("type") == "RATE_LIMITED" or error.get("status") == 429:
        return True
    text = f"{error.get('message', '')} {error.get('body', '')}".lower()
    return "rate limit" in text


def check_response(response: dict) -> dict:
    """Return the `data` of a GraphQL response, raising if it has errors."""
    errors = response.get("errors")
    if errors:
        message = "; ".join(str(e.get("message", e)) for e in errors)
        if any(_is_rate_limit(e) for e in errors):
            raise RateLimitedError(message)
        raise GraphQLError(message)
    return response["data"]


def _is_transient(response: dict) -> bool:
    return any(
        isinstance(e.get("status"), int) and e["status"] >= 500
        for e in response.get("errors") or []
    )


def make_runner(token: str, endpoint=None, retries: int = 3,
                retry_pause: float = 5) -> Runner:
    """Build the production runner, retrying GitHub's occasional 5xx errors."""
    if endpoint is None:
        from sgqlc.endpoint.http import HTTPEndpoint
        endpoint = HTTPEndpoint(
            GITHUB_GRAPHQL_URL, {"Authorization": f"bearer {token}"}
        )

    def run(query: str, variables: dict) -> dict:
        for _ in range(retries - 1):
            response = endpoint(query, variables)
            if not _is_transient(response):
                break
            time.sleep(retry_pause)
        else:
            response = endpoint(query, variables)
        return check_response(response)

    return run


def paginate(run: Runner, query: str, variables: dict,
             path: tuple) -> Iterator[dict]:
    """Yield every node of the connection found at `path` in the results."""
    cursor = None
    while True:
        data = run(query, {**variables, "cursor": cursor})
        connection = data
        for key in path:
            connection = connection[key]
        yield from connection["nodes"]
        if not connection["pageInfo"]["hasNextPage"]:
            return
        cursor = connection["pageInfo"]["endCursor"]


###############################################################################
# Queries.

PROJECT_QUERY = """
query Project($org: String!, $number: Int!) {
  organization(login: $org) {
    projectV2(number: $number) {
      id
      fields(first: 50) {
        nodes {
          ... on ProjectV2SingleSelectField { id name options { id name } }
        }
      }
    }
  }
}
"""

REPOS_QUERY = """
query Repos($org: String!, $cursor: String) {
  organization(login: $org) {
    repositories(first: 100, after: $cursor) {
      nodes { name isArchived }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

ISSUES_QUERY = """
query Issues($org: String!, $repo: String!, $cursor: String) {
  repository(owner: $org, name: $repo) {
    issues(first: 100, after: $cursor, states: OPEN) {
      nodes { id number }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

PULL_REQUESTS_QUERY = """
query PullRequests($org: String!, $repo: String!, $cursor: String) {
  repository(owner: $org, name: $repo) {
    pullRequests(first: 100, after: $cursor, states: OPEN) {
      nodes { id number }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

PROJECT_ITEMS_QUERY = """
query ProjectItems($project: ID!, $statusField: String!,
                   $schedulingField: String!, $cursor: String) {
  node(id: $project) {
    ... on ProjectV2 {
      items(first: 100, after: $cursor) {
        nodes {
          id
          content {
            __typename
            ... on Issue { id number repository { name } }
            ... on PullRequest { id number repository { name } }
          }
          status: fieldValueByName(name: $statusField) {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
          }
          scheduling: fieldValueByName(name: $schedulingField) {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
          }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""

ADD_ITEM_MUTATION = """
mutation AddItem($project: ID!, $content: ID!) {
  addProjectV2ItemById(input: {projectId: $project, contentId: $content}) {
    item { id }
  }
}
"""

SET_STATUS_MUTATION = """
mutation SetStatus($project: ID!, $item: ID!, $field: ID!, $option: String!) {
  updateProjectV2ItemFieldValue(input: {
    projectId: $project, itemId: $item, fieldId: $field,
    value: {singleSelectOptionId: $option}
  }) {
    projectV2Item { id }
  }
}
"""


def label(item: OpenItem) -> str:
    return f"[{item.repo}] {item.kind} #{item.number}"


def _single_select_field(project: dict, name: str) -> Optional[dict]:
    return next(
        (f for f in project["fields"]["nodes"] if f.get("name") == name), None
    )


def resolve_project(run: Runner, org: str, number: int) -> Project:
    """Look up the project's node ID and Status options, checking the board setup."""
    data = run(PROJECT_QUERY, {"org": org, "number": number})
    project = data["organization"]["projectV2"]
    if project is None:
        raise ValueError(f"Project {org}/{number} not found (or no access).")

    required = {
        STATUS_FIELD: (BACKLOG, PRIORITISED_BACKLOG),
        SCHEDULING_FIELD: (SCHEDULED,),
    }
    for field_name, option_names in required.items():
        field = _single_select_field(project, field_name)
        if field is None:
            raise ValueError(
                f"Project has no single-select field named {field_name!r}."
            )
        present = {o["name"] for o in field["options"]}
        missing = [o for o in option_names if o not in present]
        if missing:
            raise ValueError(
                f"{field_name!r} field is missing option(s): {', '.join(missing)}."
            )

    status = _single_select_field(project, STATUS_FIELD)
    options = {o["name"]: o["id"] for o in status["options"]}
    return Project(project["id"], status["id"], options)


def fetch_repo_names(run: Runner, org: str) -> list:
    nodes = paginate(run, REPOS_QUERY, {"org": org},
                     ("organization", "repositories"))
    return [n["name"] for n in nodes if not n["isArchived"]]


def fetch_open_items(run: Runner, org: str, repo: str) -> list:
    items = []
    for query, key, kind in (
        (ISSUES_QUERY, "issues", "Issue"),
        (PULL_REQUESTS_QUERY, "pullRequests", "PR"),
    ):
        nodes = paginate(run, query, {"org": org, "repo": repo},
                         ("repository", key))
        items.extend(OpenItem(n["id"], repo, kind, n["number"]) for n in nodes)
    return items


def _single_select_name(value: Optional[dict]) -> Optional[str]:
    return (value or {}).get("name")


def fetch_project_items(run: Runner, project_id: str) -> list:
    variables = {
        "project": project_id,
        "statusField": STATUS_FIELD,
        "schedulingField": SCHEDULING_FIELD,
    }
    items = []
    for node in paginate(run, PROJECT_ITEMS_QUERY, variables, ("node", "items")):
        content = node.get("content") or {}
        open_item = None
        # Draft issues and redacted items have no linked issue/PR.
        if content.get("id"):
            kind = "PR" if content.get("__typename") == "PullRequest" else "Issue"
            open_item = OpenItem(
                content["id"], content["repository"]["name"], kind,
                content["number"],
            )
        items.append(ProjectItem(
            node["id"],
            open_item,
            _single_select_name(node.get("status")),
            _single_select_name(node.get("scheduling")),
        ))
    return items


###############################################################################
# Sync.


def plan_sync(open_items: list, project_items: list) -> tuple:
    """
    Return (open items to add, project items to set to Backlog,
    project items to move to Prioritised Backlog).
    """
    on_board = {p.content.content_id for p in project_items if p.content}
    to_add = [i for i in open_items if i.content_id not in on_board]
    # Open items on the board with no Status, e.g. a previous run was rate
    #  limited between adding the item and setting its Status.
    open_ids = {i.content_id for i in open_items}
    to_backlog = [
        p for p in project_items
        if p.status is None and p.scheduling != SCHEDULED
        and p.content and p.content.content_id in open_ids
    ]
    # Only promote from Backlog/unset, so in-flight work is never pulled back.
    to_prioritise = [
        p for p in project_items
        if p.scheduling == SCHEDULED and p.status in (None, BACKLOG)
    ]
    return to_add, to_backlog, to_prioritise


def _set_status(run: Runner, project: Project, item_id: str, option: str) -> None:
    run(SET_STATUS_MUTATION, {
        "project": project.id,
        "item": item_id,
        "field": project.status_field_id,
        "option": project.status_options[option],
    })


def sync(run: Runner, dry_run: bool = False, pause: float = 1.0) -> SyncResult:
    result = SyncResult()
    project = resolve_project(run, ORG, PROJECT_NUMBER)
    logging.info(f"Project {ORG}/{PROJECT_NUMBER} resolved: {project.id}")

    open_items = []
    for repo in fetch_repo_names(run, ORG):
        try:
            repo_items = fetch_open_items(run, ORG, repo)
        except RateLimitedError:
            raise
        except GraphQLError as exc:
            logging.error(f"[{repo}] Could not fetch issues/PRs: {exc}")
            result.errors += 1
            continue
        logging.debug(f"[{repo}] {len(repo_items)} open issues/PRs")
        open_items.extend(repo_items)

    project_items = fetch_project_items(run, project.id)
    to_add, to_backlog, to_prioritise = plan_sync(open_items, project_items)
    result.skipped = len(open_items) - len(to_add)
    logging.info(
        f"{len(open_items)} open issues/PRs, {len(project_items)} items on "
        f"board: {len(to_add)} to add, {len(to_backlog)} missing a Status, "
        f"{len(to_prioritise)} to prioritise."
    )
    prefix = "[dry run] Would " if dry_run else ""

    def mutate(description: str, action: Callable[[], None]) -> bool:
        """Run one mutation; returns False if it failed."""
        if dry_run:
            logging.info(f"{prefix}{description}")
            return True
        try:
            action()
        except RateLimitedError:
            raise
        except GraphQLError as exc:
            logging.error(f"FAILED to {description}: {exc}")
            result.errors += 1
            return False
        logging.info(description)
        time.sleep(pause)
        return True

    try:
        # Prioritising first: few items, and the ones people are waiting on.
        for item in to_prioritise:
            name = label(item.content) if item.content else item.item_id
            if mutate(
                f"move {name} to {PRIORITISED_BACKLOG}",
                lambda: _set_status(run, project, item.item_id, PRIORITISED_BACKLOG),
            ):
                result.prioritised += 1

        for item in to_backlog:
            if mutate(
                f"set {label(item.content)} to {BACKLOG} (had no Status)",
                lambda: _set_status(run, project, item.item_id, BACKLOG),
            ):
                result.repaired += 1

        for item in to_add:
            def add_to_backlog():
                data = run(ADD_ITEM_MUTATION,
                           {"project": project.id, "content": item.content_id})
                item_id = data["addProjectV2ItemById"]["item"]["id"]
                _set_status(run, project, item_id, BACKLOG)

            if mutate(f"add {label(item)} to {BACKLOG}", add_to_backlog):
                result.added += 1
    except RateLimitedError as exc:
        # Existing items are skipped, so the next run carries on from here.
        logging.warning(
            f"Rate limited by GitHub, stopping early ({exc}). "
            "Remaining items will be handled by the next run."
        )
        result.rate_limited = True

    return result


def summarise(result: SyncResult, dry_run: bool) -> str:
    lines = [
        "## Erbregnorie sync" + (" (dry run)" if dry_run else ""),
        "",
        f"- Added to {BACKLOG}: {result.added}",
        f"- Moved to {PRIORITISED_BACKLOG}: {result.prioritised}",
        f"- Set to {BACKLOG} (had no Status): {result.repaired}",
        f"- Already on board (skipped): {result.skipped}",
        f"- Errors: {result.errors}",
    ]
    if result.rate_limited:
        lines.append("- Stopped early: rate limited by GitHub; the next run will continue.")
    return "\n".join(lines) + "\n"


def main(argv: Optional[list] = None) -> int:
    parser = ArgumentParser(
        prog="ErbregnorieUpdate",
        description=(
            "Add open SciTools issues/PRs to the Erbregnorie GitHub project."
        ),
    )
    parser.add_argument(
        "--bearer_token", required=True,
        help="GitHub token with scopes: repo, read:org, project.",
    )
    parser.add_argument(
        "--dry_run", action="store_true",
        help="Log what would change without changing the project.",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Print debug information.",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    run = make_runner(args.bearer_token)
    try:
        result = sync(run, dry_run=args.dry_run)
    except (GraphQLError, ValueError) as exc:
        logging.error(f"Sync aborted: {exc}")
        return 1

    summary = summarise(result, args.dry_run)
    logging.info("\n" + summary)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a") as f:
            f.write(summary)
    return 1 if result.errors else 0


if __name__ == "__main__":
    sys.exit(main())
