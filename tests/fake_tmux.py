#!/usr/bin/env python3
"""A stateful stand-in for the tmux calls the --here layouts make (#100).

State lives in the JSON file named by FAKE_TMUX_STATE:
  {"current": "%0", "next": 1, "windows": {"@0": {"options": {}, "panes": ["%0"]}},
   "fail": {"split-window": 2}, "calls": [[...argv...], ...]}
Pane ids are never reused. "-t %N" resolves to the window holding pane %N.
"fail" makes the Nth call of a subcommand exit 1, after recording it.
"clients_queue" answers list-clients in order, one entry per call; once it is
empty, "clients" answers.
Supports the calls the layouts make, plus kill-pane and break-pane -s for
the tests to change a window the way a user would.
"""

import fcntl
import json
import os
import shlex
import sys
import time


def main(argv):
    while argv and argv[0] in ("-S", "-f"):
        argv = argv[2:]
    if argv == ["-V"]:
        print("tmux 3.6")
        return 0
    path = os.environ["FAKE_TMUX_STATE"]
    # One call at a time, like one tmux server: concurrent runs must not lose
    # each other's writes. "delay" sleeps before a subcommand, outside the lock,
    # so a test can make two runs overlap.
    with open(path) as f:
        delay = json.load(f).get("delay", {}).get(argv[0], 0)
    if delay:
        time.sleep(delay)
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with open(path) as f:
            state = json.load(f)
        state["calls"].append(argv)
        cmd, args = argv[0], argv[1:]
        counts = state.setdefault("counts", {})
        counts[cmd] = counts.get(cmd, 0) + 1
        rc, out = 0, ""
        if state.get("fail", {}).get(cmd) == counts[cmd]:
            rc = 1
        else:
            rc, out = run(state, cmd, args)
        # Atomic replace: the unlocked "delay" read above never sees a half-written file.
        with open(path + ".tmp", "w") as f:
            json.dump(state, f)
        os.replace(path + ".tmp", path)
    sys.stdout.write(out)
    return rc


def opts(args, flags_with_value=("-t", "-F", "-c", "-s", "-n")):
    """Split tmux-style args into ({flag: value or True}, positionals)."""
    flags, pos, i = {}, [], 0
    while i < len(args):
        a = args[i]
        if a in flags_with_value:
            flags[a] = args[i + 1]
            i += 2
        elif a.startswith("-") and len(a) > 1 and not pos:
            for ch in a[1:]:
                flags["-" + ch] = True
            i += 1
        else:
            pos.append(a)
            i += 1
    return flags, pos


def window_of(state, target):
    pane = target or state["current"]
    if pane.startswith("="):
        pane = pane[1:].rstrip(":")
    for wid, win in state["windows"].items():
        if pane in win["panes"] or pane in (wid, win.get("session"), win.get("sid")):
            return wid, win, pane if pane in win["panes"] else win["panes"][0]
    raise LookupError(pane)


def run(state, cmd, args):
    flags, pos = opts(args)
    if cmd == "has-session":
        sessions = {w.get("session") for w in state["windows"].values()}
        return (0, "") if flags.get("-t", "").lstrip("=") in sessions else (1, "")
    if cmd == "new-session":
        new = "%%%d" % state["next"]
        state["next"] += 1
        wid = "@%d" % (max([int(w[1:]) for w in state["windows"]] or [-1]) + 1)
        state["windows"][wid] = {"options": {}, "panes": [new], "session": flags.get("-s"),
                                 "sid": "$" + wid[1:]}
        return 0, (new + "\n") if "-P" in flags else ""
    try:
        wid, win, pane = window_of(state, flags.get("-t") or flags.get("-s"))
    except LookupError:
        return 1, ""
    if cmd == "display-message":
        fmt = pos[0] if pos else ""
        return 0, {"#{pane_id}": pane, "#S": "fake", "#{window_id}": wid,
                   "#{session_name}": win.get("session", "fake"),
                   "#{session_id}": win.get("sid", "$0"),
                   "#{pane_dead}": str(state.get("dead", {}).get(pane, 0))}.get(fmt, fmt) + "\n"
    if cmd == "show-options":
        options = state.setdefault("pane_options", {}).setdefault(pane, {}) if "-p" in flags else win["options"]
        value = options.get(pos[0])
        if value is None:
            return (0, "") if "-q" in flags else (1, "")
        return 0, value + "\n"
    if cmd == "set-option":
        options = state.setdefault("pane_options", {}).setdefault(pane, {}) if "-p" in flags else win["options"]
        if "-u" in flags:
            options.pop(pos[0], None)
        else:
            options[pos[0]] = pos[1]
        return 0, ""
    if cmd == "split-window":
        new = "%%%d" % state["next"]
        state["next"] += 1
        win["panes"].insert(win["panes"].index(pane) + 1, new)
        state.setdefault("splits", []).append(
            {"target": pane, "dir": "h" if "-h" in flags else "v", "new": new})
        return 0, (new + "\n") if "-P" in flags else ""
    if cmd == "list-panes":
        return 0, "".join(p + "\n" for p in win["panes"])
    if cmd == "list-windows":
        return 0, "".join(w + "\n" for w, v in state["windows"].items()
                          if v.get("session") == win.get("session"))
    if cmd == "list-clients":
        if state.get("clients_queue"):
            return 0, state["clients_queue"].pop(0)
        return 0, state.get("clients", "")
    if cmd == "respawn-pane":
        state.setdefault("dead", {})[pane] = 0
        words = shlex.split(pos[-1])
        env = dict(word.split("=", 1) for word in words if "=" in word)
        ready = dict(nonce=env["DEBATE_VIEW_NONCE"], role=words[-1],
                     team=env["AGENT_TEAM"], log_dir=env["DEBATE_LOG_DIR"].rstrip("/") + "/" + env["AGENT_TEAM"])
        state.setdefault("pane_options", {}).setdefault(pane, {})["@debate-view-ready"] = json.dumps(ready)
        return 0, ""
    if cmd == "kill-session":
        session = win.get("session")
        state["windows"] = {w: v for w, v in state["windows"].items() if v.get("session") != session}
        return 0, ""
    if cmd == "select-pane":
        win["active"] = pane
        return 0, ""
    if cmd == "kill-pane":
        win["panes"].remove(pane)
        if not win["panes"]:
            del state["windows"][wid]
        return 0, ""
    if cmd == "break-pane":
        # -s PANE: move it into a new window of its own.
        src = flags.get("-s")
        _, from_win, _ = window_of(state, src)
        from_win["panes"].remove(src)
        new_id = "@%d" % (max(int(w[1:]) for w in state["windows"]) + 1)
        state["windows"][new_id] = {"options": {}, "panes": [src]}
        return 0, ""
    if cmd in ("rename-window", "select-layout", "send-keys"):
        return 0, ""
    return 1, ""


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
