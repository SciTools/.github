# Erbregnorie Draft

Proof-of-concept board sync for ESadek-MO. Same logic as erbregnorie but hardcoded to sync ESadek-MO repositories to an ESadek-MO project board.

## What it does

- **Fetches** all open issues and PRs from every ESadek-MO repository
- **Adds new items** to the board's `Backlog` status
- **Prioritizes** items tagged with `Scheduling: Scheduled` → moves them to `Prioritised Backlog`
- **Skips** items already on the board (minimal API calls)
- **Handles rate limits** gracefully (stops early, next run picks up where it left off)
- **Repairs** items left without Status if rate-limited mid-sync

## Running locally

Requires Python 3.6+ and the dependencies in `requirements.txt`.

```bash
# Install dependencies
pip install -r erbregnorie-draft/requirements.txt

# Run with your token (dry-run by default)
python erbregnorie-draft/update_project.py \
  --bearer_token "<YOUR_GITHUB_TOKEN>" \
  --dry_run \
  --verbose
```

## Running via GitHub Actions

The workflow `erbregnorie-draft.yml` is manual dispatch only. Go to Actions > Erbregnorie Draft > Run workflow:
- Leave **dry_run** checked to preview what would change
- Uncheck **dry_run** to actually sync to the board

## Board setup (one-time)

Create two single-select fields on your ESadek-MO project:

1. **`Status`** with options:
   - Backlog
   - Prioritised Backlog
   - In Progress
   - Waiting for Review
   - In Review
   - Blocked
   - Done

2. **`Scheduling`** with at least this option:
   - Scheduled

If these fields are missing or named differently, the sync will error out with a clear message.

## Hardcoded values

This version is hardcoded to:
- **Organization:** ESadek-MO
- **Project number:** 1

To change these, edit the top of `update_project.py`:
```python
ORG = "ESadek-MO"
PROJECT_NUMBER = 1
```
