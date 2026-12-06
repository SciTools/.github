# Erbregnorie board sync

[**The Erbregnorie project**](https://github.com/orgs/SciTools/projects/63)
collects every open issue and pull request from every SciTools repository in
one place.

## What the automation does

[`update_project.py`](update_project.py) runs daily at 02:22 UTC (and on
demand) via [this GitHub Action](../.github/workflows/erbregnorie.yml). Each
run it:

1. Lists every non-archived repository in the SciTools organisation.
2. Adds any open issue or PR that isn't already on the board, with
   **Status = Backlog**. Items already on the board are otherwise left alone.
3. Moves any item whose **Scheduling** field is **Scheduled** and whose
   Status is Backlog (or empty) to **Prioritised Backlog**. Items already in
   later columns (In Progress, etc.) are never moved back.
4. Sets Status = Backlog on any open issue/PR that is on the board with no
   Status (e.g. an earlier run was rate-limited part-way through adding it).

Everything after that (In Progress, In Review, Done, ...) is done by hand.
The script never removes items, and it never changes fields other than Status.

> [!NOTE]
> If you remove an *open* issue or PR from the board, the next run will add it
> back. Close it, or archive it on the board instead.

## Board setup (one-off, done by hand in the web UI)

The script checks the setup and stops with a clear error if it's wrong.

- **Status** single-select field with options named exactly: `Backlog`,
  `Prioritised Backlog` (plus any others, e.g. `In Progress`,
  `Waiting for Review`, `In Review`, `Blocked`, `Done`).
- **Scheduling** single-select field with an option named exactly `Scheduled`.
- Recommended: turn off the project's built-in *Auto-add* and
  *Item added to project → set Status* workflows so they don't fight the
  script.

## Access

The Action uses a token generated on the fly by the `scitools-ci` GitHub App
(secrets `AUTH_APP_ID` / `AUTH_APP_PRIVATE_KEY`, shared with the
[Peloton](../peloton)). The App needs read access to issues and pull requests
in all SciTools repositories, and read/write access to organisation projects.

## Running it

- **On GitHub:** Actions → *Erbregnorie* → *Run workflow*. Tick **dry_run**
  to see what would change without touching the board. The run summary lists
  how many items were added, moved, skipped and failed.
- **Locally**, with a
  [personal access token](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)
  that has the `repo`, `read:org` and `project` scopes:

  ```shell
  pip install -r erbregnorie/requirements.txt
  python erbregnorie/update_project.py --bearer_token <token> --dry_run
  ```

## First run and rate limits

The first run may need to add thousands of items. If GitHub rate-limits the
script, it stops early but still succeeds. Because existing items are skipped,
the next run picks up where it left off. Runs fail (red X) if any repository
or item couldn't be processed, or if the board setup is wrong.

## Tests

```shell
python -m unittest erbregnorie/test_update_project.py
```

The tests use a fake GitHub, so they need no token or network access.
