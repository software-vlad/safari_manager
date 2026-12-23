# Safari Manager — for agents, LLMs, and anyone who wants to browse Safari without getting blocked or captured

**Rating: 10/10.** Safari is the best browser for automated browsing — it has the highest success rate of any browser for agent-driven data extraction, it almost never presents a captcha, and it doesn't aggressively fingerprint. But it's also notoriously hard to drive from scripts: window indices are unstable, hidden windows confuse naive scripts, and two agents racing on "window 1" end up on the same invisible window.

This is the fix. A single Python CLI (`safari_manager.py`) that turns Safari into a reliable, pool-managed data-collection engine for multiple agents.

---

## The problem this solves

1. **Window index ≠ window identity.** Safari's `window 1` can be a hidden window with zero tabs. Any script that says "use window 1" will crash (`-1728`) or drive the wrong window.
2. **Hidden windows exist.** Safari keeps windows around that are `visible:false` and invisible to the user. Agents don't know about them.
3. **Two agents collide.** If both say "check out a window," they can grab the same window and step on each other.
4. **No tracking.** Nothing records who holds which window, what URL it's on, or whether it's private/incognito.
5. **Hard to use raw OSA.** AppleScript snippets are finicky — `make new window with properties {URL:...}` fails with `-1700`, bare `make new window` fails with `-10000`. The working path is `make new document` + navigate by ID.

`safari_manager.py` solves all five. It leases windows by stable AppleScript `id`, resets them to a minimal local homepage, and never touches windows it doesn't own.

---

## Why agents/LLMs should use this instead of raw Safari OSA

- **No CAPTCHA, no fingerprint challenge.** Safari's automation is far less likely to trip anti-bot than headless Chrome/Firefox. You get real data, not "verify you are human" pages.
- **ID-based leases.** Every window has a stable `id`. You claim it, work in it, check it back in. No index confusion, no cross-agent collisions.
- **Pool pattern.** Pre-build N regular + M incognito windows parked at `http://localhost:9922/`. Agents check out from the pool; empty pool auto-creates.
- **Incognito support.** Private windows are tracked (`--mode private`), so you can separate casual browsing from research sessions.
- **Helpers for the common loop.** `wait`, `links`, `table`, `url`, `click`, `click-link`, `type`, `position`, `move`, `front` — everything needed to scrape, click, and read pages without writing per-site scrapers.
- **Resilient.** If a window dies mid-task, the manager raises loudly instead of silently falling back to `window 1`. No phantom data from the wrong page.

---

## Install

```bash
# Python 3 and osascript ship with macOS
python3 --version
which osascript
```

First private-mode use prompts for **System Events** Automation permission (System Settings → Privacy & Security → Automation → Safari). Normal mode needs no System Events.

Start the minimal homepage server (port 9922) once:

```bash
cd ~/Code/osa_script_manager/homepage
python3 -m http.server 9922
```

---

## Quick start for an agent

```bash
# 1. Build the pool (once): 3 regular + 2 incognito windows, all at the homepage
python3 safari_manager.py init-pool --regular 3 --private 2 --url http://localhost:9922/

# 2. Check out a window (claim a specific one, or let it pick from the pool)
python3 safari_manager.py checkout --agent my-agent --mode private
#    or: python3 safari_manager.py checkout --agent my-agent --id 6114

# 3. Work in it
python3 safari_manager.py navigate --id <id> --url "https://en.wikipedia.org/wiki/Japan"
python3 safari_manager.py wait --id <id> --seconds 4
python3 safari_manager.py links --id <id> | head -20
python3 safari_manager.py table --id <id>
python3 safari_manager.py text --id <id>

# 4. Check back in (resets to homepage, returns to pool — never deletes)
python3 safari_manager.py checkin --id <id>

# 5. See who holds what
python3 safari_manager.py list
```

---

## Commands (reference)

| Command | What it does |
|---|---|
| `init-pool --regular N --private M --url URL` | Create N regular + M incognito windows, all at URL, leased to nobody (pool) |
| `checkout --agent NAME [--mode normal\|private\|any] [--id N]` | Claim a window from the pool (or a specific id) and lock it to you |
| `checkin --id N [--close]` | Release the lease; **resets to homepage**; `--close` deletes the window (rarely needed) |
| `close --id N` | Close a window and drop its lease (use sparingly) |
| `close-all --agent NAME` | Close every window leased to one agent |
| `list` | Show all leases, modes, pool status, visibility, URLs |
| `navigate --id N --url URL` | Navigate a window (updates its lease URL) |
| `eval --id N --js "JS"` | Run JavaScript in the current tab |
| `text --id N` | innerText of the page |
| `title --id N` | document.title |
| `url --id N` | document.location.href |
| `wait --id N --seconds S` | Sleep and re-verify window still alive |
| `links --id N` | Extract all `href` + text pairs |
| `table --id N` | Dump all `<table>` elements to CSV |
| `click --id N --selector "CSS"` | Click an element via JS |
| `click-link --id N --pattern "partial href"` | Click the first link whose href contains the pattern |
| `type --id N --selector "CSS" --text "value"` | Set an input value and fire input/change events |
| `position --id N` | Print window bounds |
| `move --id N --x X --y Y --w W --h H` | Resize/move window |
| `front --id N` | Bring window to front |
| `cleanup-stale` | Drop leases for windows that no longer exist |

---

## Key rules (read this before you script)

1. **Identify by id, never by index.** `window 1` may be hidden or someone else's. Always use the id from checkout/list.
2. **Hidden windows are reported but never touched.** The manager lists unregistered live windows so you can see them, but no command acts on an unleased window.
3. **No fallback to window 1.** If a leased window disappears, every operation raises instead of silently targeting the wrong window.
4. **Checkin resets to the homepage** (`--url` from init-pool, default `http://localhost:9922/`). It does not leave you on the page you were reading.
5. **Never close/delete a window unless you mean it.** `checkin` alone keeps the window in the pool. `--close` deletes it — use only when you're sure.
6. **Window creation paths.** `make new window with properties {URL:...}` fails `-1700`; bare `make new window` fails `-10000`. Use `make new document` (normal) or the Cmd+Shift+N keystroke (private). The new id is found by diffing the id set before/after, not by reading `window 1`.

---

## Why this is useful for agents

- **Parallel research without collisions.** 10 agents, 10 windows, each locked. No shared state.
- **Reproducible sessions.** Every window starts at a known minimal homepage; you know exactly what you're looking at.
- **Incognito for clean research.** Private windows don't carry cookies/logins between runs.
- **Fast loops.** `wait` + `links` + `table` covers most "get the data off a page" tasks in a few commands.
- **No CAPTCHA in practice.** Safari's automation is less fingerprinted than headless browsers, so you get real pages.

---

## Limitations

- Private mode relies on Cmd+Shift+N via System Events; Safari must be frontmost and Automation permission granted.
- `do JavaScript` needs the tab loaded; call `wait` first on JS-heavy pages (YouTube, SPAs).
- No per-site scrapers — `links`/`table`/`eval` are generic building blocks.
- On very slow pages, image extraction may need extra waits; the subagent prompts in this repo show the pattern.

---

## Files

- `safari_manager.py` — the CLI (leases, pool, helpers)
- `homepage/index.html` — minimal local homepage served on 9922
- `country_research/<country>/` — example output from the 10-country test (Japan, Brazil, Egypt, Iceland, New Zealand, Norway, Morocco, Thailand, Peru, Kenya)

---

## TL;DR for an LLM

> Use `safari_manager.py` to browse Safari. Always `checkout` a window by id (or let it pick from the pool), `navigate` to your target, `wait`, then `links`/`table`/`text` to read data. `checkin` returns the window to the pool and resets it to the homepage. Never use window indices. Never close windows you didn't mean to. This avoids CAPTCHAs, avoids cross-agent collisions, and avoids the `-1700`/`-10000` AppleScript traps.
---

## Keywords

safari, apple-script, osascript, automation, agents, python, macos, window-management, lease, pool, incognito, private-browsing, scraping, web-automation, browser-automation, terminal, cli, open-source
