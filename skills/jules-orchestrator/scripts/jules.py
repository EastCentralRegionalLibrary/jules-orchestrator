#!/usr/bin/env python3
"""jules.py - thin client for the Google Jules REST API (v1alpha).

Stdlib only: no jq, no curl, no pip installs. Runs anywhere python3 does.

Every subcommand prints compact text by default, because output lands in an
agent's context window and verbose JSON is expensive. Pass --json when you
need the raw payload.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API_BASE = os.environ.get("JULES_API_BASE", "https://jules.googleapis.com/v1alpha")

DAILY_LIMIT = int(os.environ.get("JULES_DAILY_LIMIT", "15"))
CONCURRENT_LIMIT = int(os.environ.get("JULES_CONCURRENT_LIMIT", "3"))
# Held back so a failed task can be respawned without waiting for the window.
DAILY_RESERVE = int(os.environ.get("JULES_DAILY_RESERVE", "2"))

QUEUE_PATH = os.environ.get("JULES_QUEUE", ".jules/queue.json")

TERMINAL = {"COMPLETED", "FAILED"}
# Whether AWAITING_* and PAUSED hold a concurrency slot is NOT documented.
# Counted as occupying, which is the safe direction: worst case we under-fill.
OCCUPYING = {
    "QUEUED",
    "PLANNING",
    "IN_PROGRESS",
    "AWAITING_PLAN_APPROVAL",
    "AWAITING_USER_FEEDBACK",
    "PAUSED",
}


def die(msg, code=1):
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def api_key():
    key = os.environ.get("JULES_API_KEY")
    if not key:
        die(
            "JULES_API_KEY is not set. Create a key at jules.google.com/settings "
            "(Settings -> API Key) and export it into the environment."
        )
    return key


def request(method, path, body=None, params=None):
    """Call the Jules API. Returns parsed JSON ({} for empty responses)."""
    url = f"{API_BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("x-goog-api-key", api_key())
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode()
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:2000]
        # Print the body verbatim: the shape of a quota-exceeded error is
        # undocumented, so the real response is the only trustworthy source.
        die(f"HTTP {e.code} on {method} {path}\n{detail}", code=2)
    except urllib.error.URLError as e:
        die(f"network failure on {method} {path}: {e.reason}", code=3)
    return json.loads(raw) if raw.strip() else {}


def sid(value):
    """Normalize a session reference to its bare id.

    Accepts 'sessions/123', '123', or a jules.google.com session URL. The API
    returns both `name` ('sessions/<x>') and `id`, and the docs' examples show
    them differing -- prefer the value carried in `name`.
    """
    value = str(value).strip()
    if value.startswith("http"):
        value = value.rstrip("/").split("/")[-1]
    return re.sub(r"^sessions/", "", value)


def parse_time(value):
    """Parse a google-datetime, tolerating fractional seconds."""
    if not value:
        return None
    cleaned = re.sub(r"\.(\d+)Z$", "Z", value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(cleaned)
    except ValueError:
        return None


def age(value):
    ts = parse_time(value)
    if not ts:
        return "?"
    mins = (datetime.now(timezone.utc) - ts).total_seconds() / 60
    if mins < 60:
        return f"{mins:.0f}m"
    if mins < 1440:
        return f"{mins / 60:.1f}h"
    return f"{mins / 1440:.1f}d"


def list_sessions(max_pages=5):
    sessions, token, pages = [], None, 0
    while pages < max_pages:
        params = {"pageSize": 100}
        if token:
            params["pageToken"] = token
        page = request("GET", "/sessions", params=params)
        sessions.extend(page.get("sessions", []))
        token = page.get("nextPageToken")
        pages += 1
        if not token:
            break
    return sessions


def get_session(session_id):
    return request("GET", f"/sessions/{sid(session_id)}")


def list_activities(session_id, page_size=100, max_pages=5):
    acts, token, pages = [], None, 0
    while pages < max_pages:
        params = {"pageSize": page_size}
        if token:
            params["pageToken"] = token
        page = request("GET", f"/sessions/{sid(session_id)}/activities", params=params)
        acts.extend(page.get("activities", []))
        token = page.get("nextPageToken")
        pages += 1
        if not token:
            break
    acts.sort(key=lambda a: a.get("createTime") or "")
    return acts


def budget():
    """Derive live quota from the server rather than a local ledger.

    The daily limit is a rolling 24h window, so counting sessions by createTime
    is exact and cannot drift out of sync the way a local counter would. It also
    correctly picks up sessions started from the Jules web UI.
    """
    sessions = list_sessions()
    now = datetime.now(timezone.utc)
    used_24h, active = 0, []
    for s in sessions:
        ts = parse_time(s.get("createTime"))
        if ts and (now - ts).total_seconds() <= 86400:
            used_24h += 1
        if s.get("state") in OCCUPYING:
            active.append(s)
    return {
        "used_24h": used_24h,
        "daily_limit": DAILY_LIMIT,
        "daily_remaining": max(0, DAILY_LIMIT - used_24h),
        "spendable": max(0, DAILY_LIMIT - DAILY_RESERVE - used_24h),
        "reserve": DAILY_RESERVE,
        "active": active,
        "active_count": len(active),
        "concurrent_limit": CONCURRENT_LIMIT,
        "free_slots": max(0, CONCURRENT_LIMIT - len(active)),
        "total_seen": len(sessions),
    }


def oldest_active_reset(active):
    """When the earliest in-window task ages out, freeing daily budget."""
    stamps = [parse_time(s.get("createTime")) for s in active]
    stamps = [t for t in stamps if t]
    if not stamps:
        return None
    return min(stamps)


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------


def cmd_budget(args):
    b = budget()
    if args.json:
        b.pop("active", None)
        print(json.dumps(b, indent=2))
        return
    print(f"daily     {b['used_24h']}/{b['daily_limit']} used in rolling 24h  "
          f"({b['daily_remaining']} left, {b['spendable']} spendable after "
          f"{b['reserve']} reserved)")
    print(f"slots     {b['active_count']}/{b['concurrent_limit']} occupied  "
          f"({b['free_slots']} free)")
    if b["active"]:
        print("\nactive:")
        for s in b["active"]:
            print(f"  {sid(s.get('name', s.get('id', '?'))):<24} "
                  f"{s.get('state', '?'):<22} {age(s.get('createTime')):>5}  "
                  f"{(s.get('title') or '')[:48]}")


def cmd_sources(args):
    params = {"pageSize": 100}
    if args.filter:
        params["filter"] = args.filter
    data = request("GET", "/sources", params=params)
    sources = data.get("sources", [])
    if args.json:
        print(json.dumps(sources, indent=2))
        return
    if not sources:
        print("no sources. Connect the repo via the Jules GitHub app at "
              "jules.google.com first -- the API cannot create sources.")
        return
    for s in sources:
        repo = s.get("githubRepo", {})
        default = (repo.get("defaultBranch") or {}).get("displayName", "?")
        slug = f"{repo.get('owner', '?')}/{repo.get('repo', '?')}"
        if args.match and args.match.lower() not in slug.lower():
            continue
        branches = [b.get("displayName") for b in repo.get("branches", [])]
        print(f"{s.get('name')}\n  repo     {slug}"
              f"{' (private)' if repo.get('isPrivate') else ''}\n"
              f"  default  {default}\n"
              f"  branches {', '.join(branches[:12]) or '-'}")


def resolve_source(ref):
    """Resolve 'owner/repo' or a full source name to (name, default_branch).

    Never construct a source name by hand. The live API returns slash-separated
    names (sources/github/Owner/Repo) while the published docs show hyphens, so
    the only reliable identifier is the `name` field from ListSources.
    """
    data = request("GET", "/sources", params={"pageSize": 100})
    wanted = ref.lower()
    for s in data.get("sources", []):
        repo = s.get("githubRepo", {})
        slug = f"{repo.get('owner', '')}/{repo.get('repo', '')}".lower()
        default = (repo.get("defaultBranch") or {}).get("displayName")
        if slug == wanted or (s.get("name") or "").lower() == wanted:
            return s.get("name"), default
    if ref.startswith("sources/"):
        return ref, None  # trust an explicit name we could not list
    die(f"no connected source matches '{ref}'. Run: jules.py sources")


def create_session(prompt, source, branch, title=None,
                   require_approval=False, auto_pr=True):
    body = {
        "prompt": prompt,
        "sourceContext": {
            "source": source,
            "githubRepoContext": {"startingBranch": branch},
        },
    }
    if title:
        body["title"] = title
    if require_approval:
        body["requirePlanApproval"] = True
    if auto_pr:
        body["automationMode"] = "AUTO_CREATE_PR"
    return request("POST", "/sessions", body=body)


def cmd_create(args):
    if args.prompt_file:
        with open(args.prompt_file) as fh:
            prompt = fh.read().strip()
    else:
        prompt = args.prompt
    if not prompt:
        die("empty prompt")

    if not args.force:
        b = budget()
        if b["free_slots"] <= 0:
            die(f"all {b['concurrent_limit']} slots occupied. Queue it instead "
                f"(jules.py queue add) or pass --force.", code=4)
        if b["spendable"] <= 0:
            reset = oldest_active_reset(b["active"])
            hint = f" Earliest rollover: {reset.isoformat()}" if reset else ""
            die(f"daily budget exhausted: {b['used_24h']}/{b['daily_limit']} used, "
                f"{b['reserve']} held in reserve.{hint} Override with --force.",
                code=4)

    source, default_branch = resolve_source(args.source)
    branch = args.branch or default_branch
    if not branch:
        die("could not determine a starting branch; pass --branch")
    if not args.branch:
        print(f"branch   {branch} (repo default)")
    s = create_session(
        prompt=prompt,
        source=source,
        branch=branch,
        title=args.title,
        require_approval=args.require_approval,
        auto_pr=not args.no_pr,
    )
    ident = sid(s.get("name", s.get("id", "")))
    print(f"created  {ident}")
    print(f"state    {s.get('state', '?')}")
    print(f"title    {s.get('title', '')}")
    if s.get("url"):
        print(f"url      {s['url']}")


def cmd_status(args):
    if args.ids:
        sessions = [get_session(i) for i in args.ids]
    else:
        sessions = [s for s in list_sessions() if s.get("state") in OCCUPYING]
        if not sessions:
            print("no active sessions")
            return
    if args.json:
        print(json.dumps(sessions, indent=2))
        return
    for s in sessions:
        ident = sid(s.get("name", s.get("id", "?")))
        print(f"{ident:<24} {s.get('state', '?'):<22} "
              f"{age(s.get('createTime')):>5}  {(s.get('title') or '')[:48]}")
        for out in s.get("outputs", []):
            pr = out.get("pullRequest") or {}
            if pr.get("url"):
                print(f"  PR  {pr['url']}")
            if out.get("changeSet"):
                print("  patch in outputs (no PR) -- retrieve with: diff")


def cmd_brief(args):
    """Show the brief a session was actually given.

    Titles are unreliable for scope checking -- they are often auto-generated or
    inherited from an earlier, narrower task. The `prompt` field is the real
    instruction, so review diffs against this, not the title.
    """
    s = get_session(args.id)
    print(f"id     {sid(s.get('name', s.get('id', '?')))}")
    print(f"title  {s.get('title', '')}")
    print(f"state  {s.get('state', '?')}")
    if s.get("url"):
        print(f"url    {s['url']}")
    for out in s.get("outputs", []):
        pr = (out.get("pullRequest") or {}).get("url")
        if pr:
            print(f"pr     {pr}")
    print("\n--- opening prompt ---")
    print(s.get("prompt", "(no prompt returned)"))

    # The opening prompt is only half the brief. Scope is routinely widened or
    # redirected mid-session, and those instructions land as userMessaged
    # activities. Reviewing a diff against the prompt alone misreads deliberate
    # expansion as scope creep.
    followups = [a for a in list_activities(args.id) if "userMessaged" in a]
    if not followups:
        print("\n--- follow-ups: none ---")
        return
    print(f"\n--- {len(followups)} follow-up instruction(s) ---")
    for a in followups:
        msg = a["userMessaged"].get("userMessage", "")
        body = msg if args.full else msg[:400] + ("..." if len(msg) > 400 else "")
        print(f"\n[{(a.get('createTime') or '')[:19].replace('T', ' ')}]\n{body}")


def summarize_activity(a):
    """One line per activity. Full text is available via `log --full`."""
    if "planGenerated" in a:
        steps = (a["planGenerated"].get("plan") or {}).get("steps", [])
        return f"plan generated ({len(steps)} steps)"
    if "planApproved" in a:
        return "plan approved"
    if "userMessaged" in a:
        return f"user: {a['userMessaged'].get('userMessage', '')[:120]}"
    if "agentMessaged" in a:
        return f"jules: {a['agentMessaged'].get('agentMessage', '')[:200]}"
    if "progressUpdated" in a:
        pu = a["progressUpdated"]
        text = pu.get("title") or pu.get("description") or a.get("description") or ""
        return f"progress: {text[:120]}"
    if "sessionCompleted" in a:
        return "SESSION COMPLETED"
    if "sessionFailed" in a:
        return f"SESSION FAILED: {a['sessionFailed'].get('reason', 'no reason given')}"
    return a.get("description", "(activity)")


def cmd_log(args):
    acts = list_activities(args.id)
    if args.json:
        print(json.dumps(acts, indent=2))
        return
    if args.limit:
        acts = acts[-args.limit:]
    for a in acts:
        line = summarize_activity(a)
        marks = []
        for art in a.get("artifacts", []):
            if "changeSet" in art:
                marks.append("diff")
            if "bashOutput" in art:
                marks.append(f"sh:{art['bashOutput'].get('exitCode', '?')}")
            if "media" in art:
                marks.append("media")
        suffix = f"  [{','.join(marks)}]" if marks else ""
        print(f"{(a.get('createTime') or '')[11:19]} {a.get('originator', '?'):<6} "
              f"{line}{suffix}")
        if args.full and "agentMessaged" in a:
            msg = a["agentMessaged"].get("agentMessage", "")
            if len(msg) > 200:  # summary already showed it in full otherwise
                print(f"    {msg}")
        if args.full and "planGenerated" in a:
            for step in (a["planGenerated"].get("plan") or {}).get("steps", []):
                print(f"    {step.get('index', '?')}. {step.get('title', '')}: "
                      f"{step.get('description', '')}")


def collect_patches(session_id):
    """Gather every patch, from activity artifacts AND session outputs.

    The Types reference lists `pullRequest` as the only SessionOutput field, but
    live sessions also return a `changeSet` there -- a session that produced code
    without opening a PR carries its patch only in outputs.
    """
    patches = []
    for a in list_activities(session_id):
        for art in a.get("artifacts", []):
            cs = art.get("changeSet")
            if cs and cs.get("gitPatch", {}).get("unidiffPatch"):
                patches.append(cs["gitPatch"])
    for out in get_session(session_id).get("outputs", []):
        cs = out.get("changeSet")
        if cs and cs.get("gitPatch", {}).get("unidiffPatch"):
            patches.append(cs["gitPatch"])
    return patches


def cmd_diff(args):
    patches = collect_patches(args.id)
    if not patches:
        print("no code changes produced yet", file=sys.stderr)
        sys.exit(5)
    chosen = patches if args.all else [patches[-1]]
    text = "\n".join(p["unidiffPatch"] for p in chosen)
    meta = patches[-1]
    print(f"# base   {meta.get('baseCommitId', '?')}", file=sys.stderr)
    print(f"# commit {meta.get('suggestedCommitMessage', '')}", file=sys.stderr)
    print(f"# patches {len(patches)} (showing {len(chosen)})", file=sys.stderr)
    if args.out:
        with open(args.out, "w") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")
        print(f"wrote {args.out}")
    elif args.stat:
        files = re.findall(r"^diff --git a/(\S+)", text, re.M)
        adds = len(re.findall(r"^\+(?!\+\+)", text, re.M))
        dels = len(re.findall(r"^-(?!--)", text, re.M))
        for f in files:
            print(f"  {f}")
        noun = "file" if len(files) == 1 else "files"
        print(f"{len(files)} {noun}, +{adds} -{dels}")
    else:
        print(text)


def cmd_checks(args):
    """Jules' own command runs -- the empirical evidence a task actually works."""
    found = False
    for a in list_activities(args.id):
        for art in a.get("artifacts", []):
            bo = art.get("bashOutput")
            if not bo:
                continue
            found = True
            code = bo.get("exitCode", "?")
            flag = "ok  " if code == 0 else "FAIL"
            print(f"{flag} exit={code}  $ {bo.get('command', '')}")
            out = (bo.get("output") or "").strip()
            if out:
                tail = out.splitlines()[-args.lines:]
                for line in tail:
                    print(f"     {line[:200]}")
    if not found:
        print("no command output recorded -- Jules may not have run tests. "
              "Verify the change yourself before landing it.")


def cmd_msg(args):
    request("POST", f"/sessions/{sid(args.id)}:sendMessage",
            body={"prompt": args.text})
    print("sent. The empty 200 only means the message was recorded -- it is not "
          "evidence Jules will act on it.")
    print("A reviving session keeps reporting COMPLETED for roughly a minute "
          "before the state flips, and the first real reply can take 4-5 "
          "minutes while the VM re-provisions. Do not conclude it failed early:")
    print(f"  jules.py watch {sid(args.id)} --deadline 480")


def cmd_approve(args):
    request("POST", f"/sessions/{sid(args.id)}:approvePlan", body={})
    print("plan approved")


def cmd_watch(args):
    """Poll server-side inside ONE tool call and report only what changed.

    Polling from the agent loop would spend Claude tokens on every tick, which
    defeats the purpose of delegating. Sleeping here costs nothing but wall time.
    """
    ids = [sid(i) for i in args.ids] if args.ids else [
        sid(s.get("name", s.get("id"))) for s in list_sessions()
        if s.get("state") in OCCUPYING
    ]
    if not ids:
        print("nothing to watch")
        return
    deadline = time.time() + args.deadline
    last, finished = {}, set()
    print(f"watching {len(ids)} session(s), up to {args.deadline}s")
    while True:
        pending = []
        for i in ids:
            if i in finished:
                continue
            s = get_session(i)
            state = s.get("state", "?")
            if last.get(i) != state:
                stamp = time.strftime("%H:%M:%S")
                print(f"{stamp} {i:<24} {state}")
                last[i] = state
            if state in TERMINAL:
                finished.add(i)
                for out in s.get("outputs", []):
                    pr = (out.get("pullRequest") or {}).get("url")
                    if pr:
                        print(f"          {i:<24} PR {pr}")
            else:
                pending.append(i)
        if not pending:
            print("all sessions terminal")
            return
        if time.time() >= deadline:
            print(f"deadline reached; still running: {', '.join(pending)}")
            return
        time.sleep(min(args.interval, max(1, deadline - time.time())))


# --------------------------------------------------------------------------
# local queue -- holds tasks not yet dispatched
# --------------------------------------------------------------------------


def load_queue():
    if not os.path.exists(QUEUE_PATH):
        return []
    with open(QUEUE_PATH) as fh:
        return json.load(fh)


def save_queue(items):
    os.makedirs(os.path.dirname(QUEUE_PATH) or ".", exist_ok=True)
    with open(QUEUE_PATH, "w") as fh:
        json.dump(items, fh, indent=2)
        fh.write("\n")


def cmd_queue(args):
    items = load_queue()
    if args.action == "list":
        if not items:
            print("queue empty")
            return
        for n, it in enumerate(items):
            status = it.get("status", "pending")
            marker = {"pending": " ", "dispatched": ">", "done": "x"}.get(status, "?")
            print(f"[{marker}] {n}  {it.get('title', '(untitled)')[:56]}"
                  + (f"  -> {it['session']}" if it.get("session") else ""))
        return
    if args.action == "add":
        if args.prompt_file:
            with open(args.prompt_file) as fh:
                prompt = fh.read().strip()
        else:
            prompt = args.prompt
        if not prompt:
            die("empty prompt")
        items.append({
            "title": args.title or prompt.splitlines()[0][:60],
            "prompt": prompt,
            "source": args.source,
            "branch": args.branch,
            "status": "pending",
        })
        save_queue(items)
        print(f"queued #{len(items) - 1}: {items[-1]['title']}")
        return
    if args.action == "remove":
        if args.index is None or not (0 <= args.index < len(items)):
            die("pass a valid --index (see: jules.py queue list)")
        removed = items.pop(args.index)
        save_queue(items)
        print(f"removed: {removed.get('title')}")
        return
    if args.action == "clear":
        save_queue([])
        print("queue cleared")


def cmd_dispatch(args):
    """Fill free concurrency slots from the queue, respecting both ceilings."""
    items = load_queue()
    pending = [it for it in items if it.get("status") == "pending"]
    if not pending:
        print("queue has nothing pending")
        return
    b = budget()
    room = min(b["free_slots"], b["spendable"])
    if args.max is not None:
        room = min(room, args.max)
    if room <= 0:
        reason = "no free slots" if b["free_slots"] <= 0 else "daily budget spent"
        print(f"dispatching nothing: {reason} "
              f"(slots {b['active_count']}/{b['concurrent_limit']}, "
              f"daily {b['used_24h']}/{b['daily_limit']})")
        return
    launched = 0
    for it in items:
        if launched >= room:
            break
        if it.get("status") != "pending":
            continue
        source_ref = it.get("source") or args.source
        if not source_ref:
            die("queue item has no source and no --source given")
        source_name, default_branch = resolve_source(source_ref)
        branch = it.get("branch") or args.branch or default_branch
        if not branch:
            die(f"no branch for '{it.get('title')}'; set one on the queue item")
        s = create_session(
            prompt=it["prompt"],
            source=source_name,
            branch=branch,
            title=it.get("title"),
            require_approval=False,
            auto_pr=True,
        )
        it["status"] = "dispatched"
        it["session"] = sid(s.get("name", s.get("id", "")))
        launched += 1
        print(f"dispatched {it['session']}  {it.get('title', '')[:48]}")
    save_queue(items)
    remaining = sum(1 for it in items if it.get("status") == "pending")
    print(f"launched {launched}; {remaining} still pending in queue")


def main():
    p = argparse.ArgumentParser(description="Google Jules API client")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("budget", help="live quota: daily window + free slots")
    b.add_argument("--json", action="store_true")
    b.set_defaults(func=cmd_budget)

    s = sub.add_parser("sources", help="list connected repositories")
    s.add_argument("--match", help="substring filter on owner/repo")
    s.add_argument("--filter", help="server-side AIP-160 filter")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_sources)

    c = sub.add_parser("create", help="start a session now")
    c.add_argument("--source", required=True, help="owner/repo or sources/<name>")
    c.add_argument("--branch", help="defaults to the repo's default branch")
    c.add_argument("--title")
    c.add_argument("--prompt")
    c.add_argument("--prompt-file")
    c.add_argument("--require-approval", action="store_true")
    c.add_argument("--no-pr", action="store_true", help="disable AUTO_CREATE_PR")
    c.add_argument("--force", action="store_true", help="skip budget preflight")
    c.set_defaults(func=cmd_create)

    st = sub.add_parser("status", help="state of given sessions, or all active")
    st.add_argument("ids", nargs="*")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    lg = sub.add_parser("log", help="activity timeline for a session")
    lg.add_argument("id")
    lg.add_argument("--limit", type=int, default=0)
    lg.add_argument("--full", action="store_true")
    lg.add_argument("--json", action="store_true")
    lg.set_defaults(func=cmd_log)

    d = sub.add_parser("diff", help="unified diff produced by a session")
    d.add_argument("id")
    d.add_argument("--out", help="write patch to file (apply with git apply)")
    d.add_argument("--stat", action="store_true", help="summary only")
    d.add_argument("--all", action="store_true", help="concatenate every patch")
    d.set_defaults(func=cmd_diff)

    br = sub.add_parser("brief", help="the prompt a session was actually given")
    br.add_argument("id")
    br.add_argument("--full", action="store_true", help="untruncated follow-ups")
    br.set_defaults(func=cmd_brief)

    ck = sub.add_parser("checks", help="commands Jules ran, with exit codes")
    ck.add_argument("id")
    ck.add_argument("--lines", type=int, default=15)
    ck.set_defaults(func=cmd_checks)

    m = sub.add_parser("msg", help="send a follow-up into a live session")
    m.add_argument("id")
    m.add_argument("text")
    m.set_defaults(func=cmd_msg)

    ap = sub.add_parser("approve", help="approve a pending plan")
    ap.add_argument("id")
    ap.set_defaults(func=cmd_approve)

    w = sub.add_parser("watch", help="block until sessions finish (one tool call)")
    w.add_argument("ids", nargs="*")
    w.add_argument("--deadline", type=int, default=480, help="seconds")
    w.add_argument("--interval", type=int, default=20, help="poll seconds")
    w.set_defaults(func=cmd_watch)

    q = sub.add_parser("queue", help="local backlog of undispatched tasks")
    q.add_argument("action", choices=["list", "add", "remove", "clear"])
    q.add_argument("--title")
    q.add_argument("--prompt")
    q.add_argument("--prompt-file")
    q.add_argument("--source")
    q.add_argument("--branch")
    q.add_argument("--index", type=int)
    q.set_defaults(func=cmd_queue)

    dp = sub.add_parser("dispatch", help="fill free slots from the queue")
    dp.add_argument("--max", type=int)
    dp.add_argument("--source", help="default source for items lacking one")
    dp.add_argument("--branch")
    dp.set_defaults(func=cmd_dispatch)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
