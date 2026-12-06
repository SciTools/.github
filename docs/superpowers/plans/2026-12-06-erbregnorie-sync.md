# Erbregnorie Board Sync Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A daily + manual GitHub Action that adds every open issue/PR in every SciTools repo to the Erbregnorie project (SciTools project 63) in `Backlog`, and moves items whose `Scheduling` is `Scheduled` from `Backlog` to `Prioritised Backlog`.

**Architecture:** Mirrors `peloton/` and `eterna-sprint/`: a self-contained `erbregnorie/update_project.py` driven by `.github/workflows/erbregnorie.yml`, authenticated by the existing `scitools-ci` app secrets. All GitHub access goes through one injectable `run(query, variables) -> data` callable (sgqlc `HTTPEndpoint` in production, a fake in tests), so all logic is unit-testable offline.

**Tech Stack:** Python ≥3.9 (stdlib + `sgqlc` HTTPEndpoint only; raw GraphQL strings, no vendored schema), `unittest`, GitHub Actions + miniconda (as `peloton.yml` on upstream/main).

**Spec:** User requirements from the session conversation (2026-12-06):
- Org `SciTools`, project number `63` ("Erbregnorie").
- Triggers: daily at 02:22 UTC, and manual.
- Scope: all SciTools repos, all **open** issues and PRs.
- New items start in Status `Backlog`. Existing items are otherwise skipped (minimal).
- If someone sets single-select field `Scheduling` = `Scheduled`, the workflow moves the item to Status `Prioritised Backlog`; everything after that is manual.
- Status options: Backlog, Prioritised Backlog, In Progress, Waiting for Review, In Review, Blocked, Done.
- Log lines formatted `[repo] Issue #123` / `[repo] PR #123`.
- Token: org-owned `scitools-ci` app (secrets `AUTH_APP_ID`, `AUTH_APP_PRIVATE_KEY`, as Peloton).
- Files live in `erbregnorie/`; workflow must be in `.github/workflows/` to run.

## Global Constraints

- Constants: `ORG = "SciTools"`, `PROJECT_NUMBER = 63`, `STATUS_FIELD = "Status"`, `BACKLOG = "Backlog"`, `PRIORITISED_BACKLOG = "Prioritised Backlog"`, `SCHEDULING_FIELD = "Scheduling"`, `SCHEDULED = "Scheduled"` (exact, case-sensitive).
- Cron `22 2 * * *`; job guarded by `if: github.repository == 'SciTools/.github'`; all `uses:` pinned to full SHAs as in upstream `peloton.yml`.
- Code must run on Python 3.9 (`from __future__ import annotations`; no `match`).
- Never write Status on an item unless it was just added, or it is `Scheduled` and its Status is `Backlog` or unset.
- Do not use GitHub search (1,000-result cap); enumerate repos and query each.

## Review Focus

1. **Scheduled item already past Backlog** (e.g. In Progress) — must NOT be pulled back to Prioritised Backlog. Test: `test_plan_sync_only_prioritises_from_backlog_or_unset`.
2. **First run adds thousands of items and hits GitHub rate limits** — stop mutating, keep the counts, succeed; the next run resumes because existing items are skipped. Test: `test_sync_stops_mutations_when_rate_limited`.
3. **One repo query fails** (permissions, transient) — log it, count an error, continue other repos, exit non-zero at the end. Test: `test_sync_continues_after_repo_failure`.
4. **Board misconfigured** (Status option renamed, field missing) — fail fast with a message naming the missing field/option, before any mutation. Test: `test_resolve_project_missing_option_raises`.
5. **Archived repos** — skipped (their issues can't be worked); and repos/items >100 must paginate. Tests: `test_fetch_repo_names_skips_archived`, `test_paginate_follows_cursors`.

---

### Task 1: Sync logic + unit tests

**Files:**
- Create: `erbregnorie/update_project.py`, `erbregnorie/test_update_project.py`, `erbregnorie/requirements.txt` (`sgqlc`)

**Interfaces (Produces):**
- `Runner = Callable[[str, dict], dict]` — returns GraphQL `data`; raises `GraphQLError`, or `RateLimitedError(GraphQLError)` for rate limits.
- `check_response(response: dict) -> dict`
- `paginate(run, query: str, variables: dict, path: tuple[str, ...]) -> Iterator[dict]` (connection at `path` has `nodes`, `pageInfo{hasNextPage endCursor}`; query takes `$cursor`)
- `@dataclass Project(id: str, status_field_id: str, status_options: dict[str, str])`
- `@dataclass ProjectItem(item_id: str, content_id: str | None, status: str | None, scheduling: str | None)`
- `@dataclass OpenItem(content_id: str, repo: str, kind: str, number: int)`; `kind in {"Issue", "PR"}`
- `label(item: OpenItem) -> str`
- `resolve_project(run, org, number) -> Project`
- `fetch_repo_names(run, org) -> list[str]`, `fetch_open_items(run, org, repo) -> list[OpenItem]`, `fetch_project_items(run, project_id) -> list[ProjectItem]`
- `plan_sync(open_items, project_items) -> tuple[list[OpenItem], list[ProjectItem]]`
- `@dataclass SyncResult(added=0, skipped=0, prioritised=0, errors=0, rate_limited=False)`
- `sync(run, dry_run=False, pause=1.0) -> SyncResult`
- `main(argv=None) -> int` — args `--bearer_token`, `--dry_run`, `--verbose`; returns 1 if `errors`, else 0; appends summary to `$GITHUB_STEP_SUMMARY` if set.

- [ ] **Step 1: Write the failing tests** — the ten named in Review Focus plus `test_check_response_*`, `test_label_formats`, `test_sync_adds_new_items_to_backlog`, `test_sync_dry_run_makes_no_mutations`, `test_sync_prioritises_scheduled_backlog_items`, using a `FakeGitHub` runner that routes on the GraphQL operation name.
- [ ] **Step 2: Run** `python3 -m unittest erbregnorie/test_update_project.py -v` — Expected: FAIL (ImportError: no `update_project`).
- [ ] **Step 3: Implement** `update_project.py` to the interfaces above; `import sgqlc` only inside `make_runner(token)`.
- [ ] **Step 4: Run** the same command — Expected: all OK.
- [ ] **Step 5: Commit** `Add Erbregnorie board sync script`.

### Task 2: Workflow + docs

**Files:**
- Create: `.github/workflows/erbregnorie.yml`, `erbregnorie/README.md`
- Modify: `README.md` (add an `./erbregnorie` bullet beside Peloton)

**Interfaces (Consumes):** `python erbregnorie/update_project.py --verbose --bearer_token <token> [--dry_run]`.

- [ ] **Step 1:** Workflow: name `Erbregnorie`; `schedule: cron "22 2 * * *"`; `workflow_dispatch` with boolean input `dry_run` (default false); steps copied from upstream `peloton.yml` (same pinned SHAs, miniconda) with `erbregnorie/requirements.txt` and the command above.
- [ ] **Step 2: Verify** `python3 -c "import yaml,sys; yaml.safe_load(open(sys.argv[1]))" .github/workflows/erbregnorie.yml` — Expected: no error (skip if PyYAML absent; then visual check against peloton.yml).
- [ ] **Step 3:** README: what it does, board setup the maintainer must do (Status options, Scheduling field with `Scheduled`, app has org Projects read/write), manual run + dry run, local run.
- [ ] **Step 4: Commit** `Add Erbregnorie workflow and docs`.
