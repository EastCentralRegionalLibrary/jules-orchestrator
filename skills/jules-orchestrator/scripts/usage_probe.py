#!/usr/bin/env python3
"""usage_probe.py - make Claude Code's own rate-limit data readable by a skill.

Claude Code has no API for "how much quota is left". It does push the numbers
to one place: the status line command receives `rate_limits` on stdin, with
five-hour and seven-day used percentages straight from the server.

This script sits in that position. In `statusline` mode it records the snapshot
to disk and prints a short line for display; in `read` mode it reports the last
snapshot and a delegate/hold verdict. The status line runs locally and consumes
no tokens, so the measurement is free.

Wire it up in the repo's .claude/settings.json (project settings reach cloud
sessions; ~/.claude does not):

    {"statusLine": {"type": "command",
                    "command": "python3 .claude/skills/jules-orchestrator/scripts/usage_probe.py statusline",
                    "refreshInterval": 30}}

Then read it with:  python3 usage_probe.py read

Caveats worth knowing before trusting the number:
  - `rate_limits` appears only for Claude.ai subscribers (Pro/Max) and only
    after the first API response of a session. Early reads return unknown.
  - Whether status line commands run at all in Claude Code web cloud sessions
    is unverified. If `read` reports no snapshot after several turns, they
    don't, and the skill must fall back to observable proxies.
  - Both facts mean: absence of data is never evidence of low usage.
"""

import json
import os
import sys
import time

SNAPSHOT = os.environ.get("CLAUDE_USAGE_SNAPSHOT", "/tmp/claude_usage.json")

# Delegate once a window passes this; below it, doing the work directly is fine.
DELEGATE_AT = float(os.environ.get("JULES_DELEGATE_AT", "60"))
# Stop dispatching entirely and reserve what's left for reviewing and landing.
RESERVE_AT = float(os.environ.get("JULES_RESERVE_AT", "80"))


def pct(window):
    if not isinstance(window, dict):
        return None
    value = window.get("used_percentage")
    return float(value) if isinstance(value, (int, float)) else None


def human_reset(epoch):
    if not isinstance(epoch, (int, float)):
        return ""
    delta = epoch - time.time()
    if delta <= 0:
        return "due"
    if delta < 3600:
        return f"{delta / 60:.0f}m"
    return f"{delta / 3600:.1f}h"


def mode_statusline():
    """Read Claude Code's JSON on stdin, persist rate limits, print one line."""
    try:
        data = json.load(sys.stdin)
    except Exception:
        print("")
        return

    limits = data.get("rate_limits") or {}
    snapshot = {
        "captured_at": time.time(),
        "five_hour": limits.get("five_hour"),
        "seven_day": limits.get("seven_day"),
        "context_used_percentage": (data.get("context_window") or {}).get(
            "used_percentage"
        ),
        "session_id": data.get("session_id"),
        "model": (data.get("model") or {}).get("display_name"),
    }
    try:
        tmp = f"{SNAPSHOT}.{os.getpid()}"
        with open(tmp, "w") as fh:
            json.dump(snapshot, fh)
        os.replace(tmp, SNAPSHOT)  # atomic; a concurrent read never sees half
    except Exception:
        pass  # a status line must never fail loudly

    five, seven = pct(snapshot["five_hour"]), pct(snapshot["seven_day"])
    parts = [f"[{snapshot['model'] or '?'}]"]
    if five is not None:
        parts.append(f"5h {five:.0f}%")
    if seven is not None:
        parts.append(f"7d {seven:.0f}%")
    if five is None and seven is None:
        parts.append("quota n/a")
    print(" | ".join(parts))


def mode_read():
    if not os.path.exists(SNAPSHOT):
        print("usage: UNKNOWN -- no snapshot at " + SNAPSHOT)
        print("The status line probe has not run. Either it is not configured, "
              "or status line commands do not run on this surface.")
        print("verdict: cannot measure; judge from observable signals instead "
              "and do not claim a quota number.")
        sys.exit(3)

    with open(SNAPSHOT) as fh:
        snap = json.load(fh)

    five, seven = pct(snap.get("five_hour")), pct(snap.get("seven_day"))
    stale_min = (time.time() - snap.get("captured_at", 0)) / 60

    if five is None and seven is None:
        print(f"usage: UNKNOWN -- snapshot exists ({stale_min:.0f}m old) but "
              "carries no rate_limits")
        print("Expected before the first API response of a session, or on a "
              "plan that does not report limits.")
        print("verdict: cannot measure; do not claim a quota number.")
        sys.exit(3)

    if five is not None:
        print(f"5h  {five:5.1f}% used   resets in "
              f"{human_reset((snap.get('five_hour') or {}).get('resets_at'))}")
    if seven is not None:
        print(f"7d  {seven:5.1f}% used   resets in "
              f"{human_reset((snap.get('seven_day') or {}).get('resets_at'))}")
    ctx = snap.get("context_used_percentage")
    if isinstance(ctx, (int, float)):
        print(f"ctx {ctx:5.1f}% of context window")
    print(f"age {stale_min:.0f}m")

    worst = max(v for v in (five, seven) if v is not None)
    if worst >= RESERVE_AT:
        print(f"\nverdict: RESERVE ({worst:.0f}% >= {RESERVE_AT:.0f}%). Stop "
              "dispatching new work. Spend what is left reviewing and landing "
              "what Jules already returned.")
    elif worst >= DELEGATE_AT:
        print(f"\nverdict: DELEGATE ({worst:.0f}% >= {DELEGATE_AT:.0f}%). Hand "
              "self-contained tasks to Jules; keep judgment work here.")
    else:
        print(f"\nverdict: NORMAL ({worst:.0f}%). Delegate for throughput if "
              "useful, not out of budget pressure.")

    if stale_min > 30:
        print("note: snapshot is stale; the probe may have stopped running.")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "read"
    if mode == "statusline":
        mode_statusline()
    elif mode == "read":
        mode_read()
    else:
        print("usage: usage_probe.py [statusline|read]", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
