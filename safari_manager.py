#!/usr/bin/env python3
"""
safari_manager.py — a pool-based Safari window lease manager.

Model: instead of launching windows on demand, you pre-build a pool of N
regular + M incognito windows, all parked at google.com. Agents `checkout`
any available window from the pool, do their work, then `checkin` (which
resets the window to google.com and returns it to the pool). If the pool is
empty, checkout auto-creates one window.

Windows are identified by AppleScript `id` (stable), never by index. Hidden
windows (visible:false) that Safari keeps around are reported but never
touched.

Safari's AppleScript does NOT expose private-browsing state on a window, so
we cannot look at an arbitrary existing window and tell if it's incognito.
We track mode in the lease registry (we know what we created). For pre-existing
windows not created by this tool, mode is recorded as "unknown".

Usage:
  safari_manager.py init-pool --regular N --private M
  safari_manager.py checkout --agent NAME [--mode normal|private|any]
  safari_manager.py list
  safari_manager.py checkin --id N [--close]
  safari_manager.py close --id N
  safari_manager.py close-all --agent NAME
  safari_manager.py cleanup-stale
  safari_manager.py navigate --id N --url URL
  safari_manager.py eval --id N --js "..."
  safari_manager.py text --id N
  safari_manager.py title --id N
  safari_manager.py wait --id N --seconds S
  safari_manager.py links --id N
  safari_manager.py table --id N

Requires: python3, osascript, System Events Automation permission for Safari
(private mode uses Cmd+Shift+N keystroke; Safari must be frontmost).
"""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

REG_DIR = Path.home() / ".safari_manager"
REG_FILE = REG_DIR / "registry.json"
LOCK_FILE = REG_DIR / "registry.lock"
DEFAULT_URL = "http://localhost:9922/"


def _ensure():
    REG_DIR.mkdir(parents=True, exist_ok=True)


def _lock():
    _ensure()
    f = open(LOCK_FILE, "w")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def _load():
    _ensure()
    if not REG_FILE.exists():
        return {"windows": {}}
    try:
        return json.loads(REG_FILE.read_text())
    except Exception:
        return {"windows": {}}


def _save(data):
    REG_FILE.write_text(json.dumps(data, indent=2))


def osa(lines):
    args = []
    for ln in lines:
        args += ["-e", ln]
    r = subprocess.run(["osascript"] + args, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"osascript failed: {r.stderr.strip()}")
    return r.stdout.strip()


def live_window_ids():
    try:
        out = osa(['tell application "Safari" to get id of every window'])
    except RuntimeError:
        return set()
    ids = set()
    for part in out.split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


def window_info(wid):
    if wid not in live_window_ids():
        return None
    try:
        props = osa([f'tell application "Safari" to get properties of window id {wid}'])
    except RuntimeError:
        return {"id": wid, "name": "?", "visible": "?", "tab": "?"}
    info = {"id": wid}
    for item in props.split(", "):
        if ":" in item:
            k, v = item.split(":", 1)
            info[k.strip()] = v.strip()
    return info


def create_window(mode, url=DEFAULT_URL):
    """Create a new Safari window and return its id via id-set diff (never index)."""
    before = live_window_ids()
    osa(['tell application "Safari" to activate'])
    time.sleep(0.5)

    if mode == "private":
        # Safari AppleScript has no private-window property. Use the real
        # menu shortcut so Safari opens an incognito window.
        osa([
            'tell application "System Events" to tell process "Safari"',
            '  keystroke "n" using {command down, shift down}',
            'end tell',
        ])
    else:
        # `make new window with properties {URL:...}` fails (-1700) on this
        # Safari build; bare `make new window` fails (-10000). `make new
        # document` opens a new window — the working path.
        osa(['tell application "Safari" to make new document'])

    for _ in range(30):
        time.sleep(0.1)
        new = live_window_ids() - before
        if new:
            break
    else:
        raise RuntimeError("new Safari window did not appear")

    wid = max(new)
    if url:
        navigate(wid, url)
    info = window_info(wid)
    if info is None:
        raise RuntimeError(f"window {wid} vanished immediately")
    visible = info.get("visible", "true")
    if visible in ("false", "missing value"):
        raise RuntimeError(f"new window {wid} is not visible")
    return wid


def navigate(wid, url):
    if wid not in live_window_ids():
        raise RuntimeError(f"window {wid} no longer exists; refusing to fall back")
    osa([f'tell application "Safari" to set URL of current tab of window id {wid} to "{url}"'])


def close_window(wid):
    if wid not in live_window_ids():
        return False
    try:
        osa([f'tell application "Safari" to close window id {wid}'])
    except RuntimeError:
        return False
    return True


def run_js(wid, js):
    if wid not in live_window_ids():
        raise RuntimeError(f"window {wid} no longer exists; refusing to fall back")
    escaped = js.replace("\\", "\\\\").replace('"', '\\"')
    return osa([
        f'tell application "Safari" to do JavaScript "{escaped}" in current tab of window id {wid}',
    ])


def pool_candidates(data, mode):
    """Return leased-to-nobody window ids that exist and are visible."""
    live = live_window_ids()
    candidates = []
    for wid, entry in data["windows"].items():
        wid_i = int(wid)
        if entry.get("agent"):
            continue  # already leased
        if wid_i not in live:
            continue
        info = window_info(wid_i)
        if info is None or str(info.get("visible", "")).lower() != "true":
            continue
        if mode == "any":
            candidates.append(wid_i)
        elif entry.get("mode") == mode or entry.get("mode") == "unknown":
            candidates.append(wid_i)
    return sorted(candidates)


def cmd_init_pool(args):
    lock = _lock()
    try:
        data = _load()
        # First close any existing leased windows so we start clean
        for wid in list(data["windows"]):
            close_window(int(wid))
        data["windows"] = {}

        home = args.url or DEFAULT_URL
        created = {"regular": 0, "private": 0}
        for _ in range(args.regular):
            wid = create_window("normal", home)
            data["windows"][str(wid)] = {
                "agent": None,
                "mode": "normal",
                "url": home,
                "token": None,
                "checked_out_at": None,
                "in_pool": True,
            }
            created["regular"] += 1
            time.sleep(1.0)

        for _ in range(args.private):
            wid = create_window("private", home)
            data["windows"][str(wid)] = {
                "agent": None,
                "mode": "private",
                "url": home,
                "token": None,
                "checked_out_at": None,
                "in_pool": True,
            }
            created["private"] += 1
            time.sleep(1.0)

        _save(data)
        print(f"INIT_POOL regular={created['regular']} private={created['private']} "
              f"total={created['regular'] + created['private']} url={home}")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def cmd_checkout(args):
    lock = _lock()
    try:
        data = _load()
        agent = args.agent or os.environ.get("SAFARI_AGENT") or f"agent-{os.getpid()}"
        mode = args.mode or "any"

        # If --id specified, claim that specific window
        if args.id is not None:
            key = str(args.id)
            if key not in data["windows"]:
                print(f"NOT_FOUND id={args.id} (not in registry)")
                return
            entry = data["windows"][key]
            if entry.get("agent"):
                print(f"ALREADY_LEASED id={args.id} agent={entry['agent']}")
                return
            entry["agent"] = agent
            entry["token"] = uuid.uuid4().hex[:8]
            entry["checked_out_at"] = time.time()
            entry["in_pool"] = False
            _save(data)
            print(f"CHECKED_OUT id={args.id} agent={agent} mode={entry['mode']} "
                  f"token={entry['token']} (specific window)")
            return

        candidates = pool_candidates(data, mode)
        if not candidates:
            # Pool empty — auto-create one
            wid = create_window(mode if mode != "any" else "normal", DEFAULT_URL)
            data["windows"][str(wid)] = {
                "agent": agent,
                "mode": mode if mode != "any" else "normal",
                "url": DEFAULT_URL,
                "token": uuid.uuid4().hex[:8],
                "checked_out_at": time.time(),
                "in_pool": False,
            }
            _save(data)
            print(f"CHECKED_OUT id={wid} agent={agent} mode={data['windows'][str(wid)]['mode']} "
                  f"token={data['windows'][str(wid)]['token']} (created, pool empty)")
            return

        wid = candidates[0]
        entry = data["windows"][str(wid)]
        entry["agent"] = agent
        entry["token"] = uuid.uuid4().hex[:8]
        entry["checked_out_at"] = time.time()
        entry["in_pool"] = False
        _save(data)
        print(f"CHECKED_OUT id={wid} agent={agent} mode={entry['mode']} "
              f"token={entry['token']} (from pool)")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def cmd_checkin(args):
    lock = _lock()
    try:
        data = _load()
        key = str(args.id)
        if key not in data["windows"]:
            print(f"NOT_FOUND id={args.id} (not in registry)")
        else:
            entry = data["windows"][key]
            entry["agent"] = None
            entry["token"] = None
            entry["checked_out_at"] = None
            entry["in_pool"] = True
            # ALWAYS reset to DEFAULT_URL (homepage) — never to the page the agent visited
            try:
                navigate(args.id, DEFAULT_URL)
            except RuntimeError:
                pass
            entry["url"] = DEFAULT_URL
            _save(data)
            print(f"CHECKED_IN id={args.id} agent={entry.get('agent') or '—'} "
                  f"mode={entry['mode']} reset to {DEFAULT_URL}")
        if args.close:
            if close_window(args.id):
                print(f"  closed window {args.id}")
            else:
                print(f"  window {args.id} already gone")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def cmd_list(args):
    data = _load()
    live = live_window_ids()
    print(f"{'ID':>8}  {'AGENT':<18}  {'MODE':<10}  {'IN_POOL':<8}  {'VISIBLE':<8}  {'TOKEN':<10}  URL")
    print("-" * 110)
    for wid, e in sorted(data["windows"].items(), key=lambda kv: int(kv[0])):
        info = window_info(int(wid))
        if info is None:
            vis = "GONE"
        else:
            vis = "yes" if str(info.get("visible", "")).lower() in ("true",) else "no"
        agent = e.get("agent") or "—"
        pool = "yes" if e.get("in_pool") else "no"
        print(f"{wid:>8}  {agent:<18}  {e.get('mode','?'):<10}  {pool:<8}  {vis:<8}  "
              f"{e.get('token') or '':<10}  {e.get('url') or ''}")
    stray = live - {int(w) for w in data["windows"]}
    if stray:
        print("\nUnregistered live Safari windows (never touched by this manager):")
        for wid in sorted(stray):
            info = window_info(wid)
            if info:
                print(f"  id={wid} name={info.get('name','?')} visible={info.get('visible','?')}")


def cmd_navigate(args):
    lock = _lock()
    try:
        data = _load()
        key = str(args.id)
        if key not in data["windows"]:
            print(f"NOT_FOUND id={args.id} (not in registry)")
            return
        navigate(args.id, args.url)
        data["windows"][key]["url"] = args.url
        _save(data)
        print(f"NAVIGATED id={args.id} url={args.url}")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def cmd_eval(args):
    print(run_js(args.id, args.js))


def cmd_text(args):
    print(run_js(args.id, "document.body ? document.body.innerText : ''"))


def cmd_title(args):
    print(run_js(args.id, "document.title"))


def cmd_wait(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    time.sleep(args.seconds)
    if args.id not in live_window_ids():
        print(f"GONE id={args.id} after wait")
        sys.exit(1)
    info = window_info(args.id)
    print(f"WAITED id={args.id} alive=yes visible={info.get('visible','?')}")


def _js_array_expr():
    return ("Array.from(document.querySelectorAll('a[href]'))"
            ".map(a => [a.href, (a.innerText||'').trim()])")


def cmd_links(args):
    js = _js_array_expr() + "; JSON.stringify(" + _js_array_expr().split(";")[0].replace("Array.from", "Array.from") + ")"
    # simpler: build inline
    js = ("const r = Array.from(document.querySelectorAll('a[href]'))"
          ".map(a => [a.href, (a.innerText||'').trim()]); JSON.stringify(r)")
    out = run_js(args.id, js)
    try:
        items = json.loads(out)
    except Exception:
        print(out)
        return
    for href, text in items:
        print(f"{href}\t{text}")


def _csv_escape(field):
    field = "" if field is None else str(field)
    if any(c in field for c in ',"\n\r'):
        return '"' + field.replace('"', '""') + '"'
    return field


def cmd_table(args):
    js = ("JSON.stringify(Array.from(document.querySelectorAll('table')).map(t => "
          "Array.from(t.rows).map(r => Array.from(r.cells).map(c => c.innerText.trim())))")
    out = run_js(args.id, js)
    try:
        tables = json.loads(out)
    except Exception:
        print(out)
        return
    if not tables:
        print("NO_TABLES")
        return
    for ti, rows in enumerate(tables):
        print(f"# table {ti + 1} ({len(rows)} rows)")
        for row in rows:
            print(",".join(_csv_escape(c) for c in row))



def cmd_url(args):
    print(run_js(args.id, "document.location.href"))


def cmd_wait(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    time.sleep(args.seconds)
    if args.id not in live_window_ids():
        print(f"GONE id={args.id} after wait")
        sys.exit(1)
    info = window_info(args.id)
    print(f"WAITED id={args.id} alive=yes visible={info.get('visible','?')}")


def cmd_position(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    try:
        raw = osa([f'tell application "Safari" to get bounds of window id {args.id}'])
    except RuntimeError:
        raw = "?"
    print(f"POSITION id={args.id} bounds={raw}")


def cmd_move(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    osa([f'tell application "Safari" to set bounds of window id {args.id} to {{{args.x}, {args.y}, {args.w}, {args.h}}}'])
    print(f"MOVED id={args.id} to x={args.x} y={args.y} w={args.w} h={args.h}")


def cmd_front(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    osa(['tell application "Safari"', f'  set index of window id {args.id} to 1', 'end tell'])
    print(f"FRONT id={args.id}")


def cmd_click(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    sel = args.selector.replace("\\", "\\\\").replace('"', '\\"')
    js = (f"const e = document.querySelector('{sel}'); "
          f"if(!e) throw 'no element matching {sel}'; e.click(); 'clicked {sel}'")
    print(run_js(args.id, js))


def cmd_click_link(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    pat = args.pattern.replace("\\", "\\\\").replace('"', '\\"')
    js = (f"const els = Array.from(document.querySelectorAll('a[href]')); "
          f"const m = els.find(a => a.href.includes('{pat}')); "
          f"if(!m) throw 'no link matching {pat}'; m.click(); 'clicked link {pat}'")
    print(run_js(args.id, js))


def cmd_type(args):
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    sel = args.selector.replace("\\", "\\\\").replace('"', '\\"')
    text = args.text.replace("\\", "\\\\").replace('"', '\\"')
    js = (f"const i = document.querySelector('{sel}'); "
          f"if(!i) throw 'no element matching {sel}'; "
          f"i.focus(); i.value = ''; i.value = '{text}'; "
          f"i.dispatchEvent(new Event('input',{{bubbles:true}})); "
          f"i.dispatchEvent(new Event('change',{{bubbles:true}})); 'typed in {sel}'")
    print(run_js(args.id, js))


def cmd_close(args):
    lock = _lock()
    try:
        data = _load()
        if close_window(args.id):
            print(f"CLOSED id={args.id}")
        else:
            print(f"ALREADY_GONE id={args.id}")
        data["windows"].pop(str(args.id), None)
        _save(data)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def cmd_close_all(args):
    lock = _lock()
    try:
        data = _load()
        agent = args.agent or os.environ.get("SAFARI_AGENT")
        targets = [wid for wid, e in data["windows"].items()
                   if agent is None or e["agent"] == agent]
        for wid in targets:
            close_window(int(wid))
            data["windows"].pop(wid, None)
        _save(data)
        print(f"CLOSED {len(targets)} windows for agent={agent or 'ALL'}")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()



def cmd_upload(args):
    """Upload a local file to a file input via System Events file picker.
    Usage: safari_manager.py upload --id N --selector "CSS" --path /abs/path/to/file
    Clicks the input to open the native file dialog, types the path, presses Enter.
    """
    if args.id not in live_window_ids():
        print(f"GONE id={args.id}")
        sys.exit(1)
    sel = args.selector.replace("\\", "\\\\").replace('"', '\\"')
    path = args.path.replace('"', '\\"')
    js = (f"const e = document.querySelector('{sel}'); "
          f"if(!e) throw 'no element matching {sel}'; "
          f"e.click(); 'clicked {sel}'")
    print(run_js(args.id, js))
    time.sleep(1.0)
    osa(['tell application "Safari" to activate'])
    time.sleep(0.5)
    osa([
        'tell application "System Events" to tell process "Safari"',
        f'  keystroke "{path}"',
        '  key code 36',
        'end tell',
    ])
    time.sleep(1.5)
    print(f"UPLOAD_SENT id={args.id} path={args.path}")


def cmd_cleanup(args):
    lock = _lock()
    try:
        data = _load()
        live = live_window_ids()
        removed = [w for w in list(data["windows"]) if int(w) not in live]
        for w in removed:
            del data["windows"][w]
        _save(data)
        print(f"Removed {len(removed)} stale lease(s): {removed}")
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def main():
    p = argparse.ArgumentParser(description="Safari window pool lease manager")
    sub = p.add_subparsers(dest="cmd", required=True)

    ip = sub.add_parser("init-pool")
    ip.add_argument("--regular", type=int, default=0)
    ip.add_argument("--private", type=int, default=0)
    ip.add_argument("--url", default=None)
    ip.set_defaults(func=cmd_init_pool)

    c = sub.add_parser("checkout")
    c.add_argument("--agent", default=None)
    c.add_argument("--mode", choices=["normal", "private", "any"], default="any")
    c.add_argument("--id", type=int, default=None, help="Claim a specific window id from the pool")
    c.set_defaults(func=cmd_checkout)

    sub.add_parser("list").set_defaults(func=cmd_list)

    ci = sub.add_parser("checkin")
    ci.add_argument("--id", type=int, required=True)
    ci.add_argument("--close", action="store_true")
    ci.set_defaults(func=cmd_checkin)

    n = sub.add_parser("navigate")
    n.add_argument("--id", type=int, required=True)
    n.add_argument("--url", required=True)
    n.set_defaults(func=cmd_navigate)

    e = sub.add_parser("eval")
    e.add_argument("--id", type=int, required=True)
    e.add_argument("--js", required=True)
    e.set_defaults(func=cmd_eval)

    t = sub.add_parser("text")
    t.add_argument("--id", type=int, required=True)
    t.set_defaults(func=cmd_text)

    ti = sub.add_parser("title")
    ti.add_argument("--id", type=int, required=True)
    ti.set_defaults(func=cmd_title)

    lk = sub.add_parser("links")
    lk.add_argument("--id", type=int, required=True)
    lk.set_defaults(func=cmd_links)

    tb = sub.add_parser("table")
    tb.add_argument("--id", type=int, required=True)
    tb.set_defaults(func=cmd_table)

    u = sub.add_parser("url")
    u.add_argument("--id", type=int, required=True)
    u.set_defaults(func=cmd_url)

    w = sub.add_parser("wait")
    w.add_argument("--id", type=int, required=True)
    w.add_argument("--seconds", type=float, default=1.0)
    w.set_defaults(func=cmd_wait)

    pos = sub.add_parser("position")
    pos.add_argument("--id", type=int, required=True)
    pos.set_defaults(func=cmd_position)

    mv = sub.add_parser("move")
    mv.add_argument("--id", type=int, required=True)
    mv.add_argument("--x", type=int, required=True)
    mv.add_argument("--y", type=int, required=True)
    mv.add_argument("--w", type=int, required=True)
    mv.add_argument("--h", type=int, required=True)
    mv.set_defaults(func=cmd_move)

    fr = sub.add_parser("front")
    fr.add_argument("--id", type=int, required=True)
    fr.set_defaults(func=cmd_front)

    ck = sub.add_parser("click")
    ck.add_argument("--id", type=int, required=True)
    ck.add_argument("--selector", required=True)
    ck.set_defaults(func=cmd_click)

    clk = sub.add_parser("click-link")
    clk.add_argument("--id", type=int, required=True)
    clk.add_argument("--pattern", required=True)
    clk.set_defaults(func=cmd_click_link)

    ty = sub.add_parser("type")
    ty.add_argument("--id", type=int, required=True)
    ty.add_argument("--selector", required=True)
    ty.add_argument("--text", required=True)
    ty.set_defaults(func=cmd_type)

    cl = sub.add_parser("close")
    cl.add_argument("--id", type=int, required=True)
    cl.set_defaults(func=cmd_close)

    ca = sub.add_parser("close-all")
    ca.add_argument("--agent", default=None)
    ca.set_defaults(func=cmd_close_all)

    cu = sub.add_parser("cleanup-stale")
    cu.set_defaults(func=cmd_cleanup)

    up = sub.add_parser("upload")
    up.add_argument("--id", type=int, required=True)
    up.add_argument("--selector", required=True)
    up.add_argument("--path", required=True)
    up.set_defaults(func=cmd_upload)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()