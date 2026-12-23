---
name: safari-manager
description: Browsing Safari reliably with the lease manager — init pool, checkout/checkin by window id, scrape with wait/links/table, never indices or close
---

# Safari Manager skill

Use this when the task requires browsing Safari and extracting data/clicking/typing on pages for multiple agents or parallel runs.

## Setup (once)
- Binary: `~/Code/osa_script_manager/safari_manager.py` (python3 + osascript).
- Homepage server on 9922: `cd ~/Code/osa_script_manager/homepage && python3 -m http.server 9922` (background).
- Build pool: `python3 ~/Code/osa_script_manager/safari_manager.py init-pool --regular N --private M --url http://localhost:9922/`.
- Private mode needs System Events Automation permission for Safari.

## Rules (hard)
1. Never use window indices (`window 1`). Always act on the id returned by checkout/list.
2. Every window id from `list` is the identity; re-verify with `wait`/`title` before trusting it.
3. Never close/delete a window you didn't intend. `checkin` returns it to the pool and resets it to the homepage URL. `--close` deletes it.
4. `checkin` always resets to the init-pool URL (default http://localhost:9922/), not the page you were on.
5. Hidden windows (visible:false) are reported by `list` but never acted on.
6. If a window vanishes mid-task, error out; do not fall back to another window.

## Workflow
1. `checkout --agent <name> [--mode private|normal|any] [--id N]` → prints id/token. Prefer `--id N` when a specific window is assigned.
2. `navigate --id N --url <url>` then `wait --id N --seconds 3-4` (JS-heavy pages need more).
3. Extract: `title`, `url`, `text`, `links`, `table`; interact with `click --selector`, `click-link --pattern`, `type --selector --text`.
4. `checkin --id N` to release (resets to homepage, returns to pool).

## Gotchas
- `make new window with properties {URL:...}` fails -1700; bare `make new window` fails -10000. Manager uses `make new document` (normal) or Cmd+Shift+N (private).
- `do JavaScript` needs a loaded tab; call `wait` first.
- `links` on JS-heavy pages may return audio/empty; fetch image URLs from Commons API instead.
- Concurrent checkouts need the file lock (built in); avoid spawning many pool checkouts in parallel without the lock.

## Verification
- `list` must show your window with agent=<name>, in_pool=no, URL=target.
- After `checkin`, `list` shows in_pool=yes and URL=http://localhost:9922/.
