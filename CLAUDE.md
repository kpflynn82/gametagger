@AGENTS.md

This repository is public, and `main` feeds the live site. Several Claude sessions (cloud, desktop, terminal) work on it at
the same time. GitHub is the shared record.

## Start here

1. `git fetch`, then see what is in progress: `gh pr list`, or `git branch -r --sort=-committerdate | head`. If another
   session is changing the same files, tell the owner before you start.
2. Make your own branch from `origin/main`. Never push to another session's branch.
3. `docs/EXECUTION_STATUS.md` is a long log and not in date order. Don't read all of it. Run
   `grep -n '^##' docs/EXECUTION_STATUS.md` and read the sections about your area.
4. For tagging work the plan of record is `docs/NEXT_IMPROVEMENTS_PLAN.md`. Mark steps done there.

## Rules

- Never push to `main`. Merge only when the owner names that pull request in your conversation. A yes covers that one only.
- Never write anything about the owner's work, job search, family or home, in a file, commit or pull request.
- Paid runs: pass a `--budget-usd` no higher than the owner authorized for this task. The ledger in `benchmark-runs/` is local
  to each machine, so you can't see what other sessions spent. Write each run's cost in the status log.
- `benchmark-runs/` also holds downloaded store media. It is never committed. Rebuild it with `gametagger-compare dossiers`.
- Keys live in the environment or in a `.env` file. Never commit them, print them or paste them into chat.

## Finish here

1. Run what GitHub runs: `uv run --frozen pytest -q`, `uv run --frozen ruff check .`, `uv run --frozen ruff format --check .`
2. **Numbers:** before a new figure or comparison goes on the site or to the owner, have the `skeptic` agent try to disprove it.
3. **Site:** `web/index.html` is built from `experiments/jev-vs-legacy/site/dashboard-template.html` by `refresh_web.py` in the
   same folder, so never edit it by hand. Look at each changed page at 1280 and 390 pixels wide.
4. **Collectors** (`fortnite_radar.py`, `roblox_radar.py`): a missed day can't be fetched later. Try the change on a copy of the
   data branch, including a damaged file, a run that passes midnight and a list longer than the limit. Say what is dropped.
5. Add a section at the end of the status log, 15 lines at most: what changed, what you measured, spend, what is left.
6. Tell the owner in plain words: the result first, what you tested, what you did not, and what needs his yes.
