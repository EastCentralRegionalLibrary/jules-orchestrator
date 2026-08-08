---
name: jules-orchestrator
description: Delegate coding work to Google Jules, an asynchronous agent that runs tasks in its own cloud VM and opens pull requests. Use this skill whenever Claude Code usage limits are close, whenever the user mentions being low on quota, rate limits, conserving tokens, or wanting to "save budget" — and also whenever they say delegate, outsource, hand off, offload, farm out, background task, async task, or mention Jules by name. Use it to queue up a batch of work, dispatch queued tasks into free Jules slots, check the status of running Jules sessions, pull diffs or test output back from Jules, send follow-up instructions to a live session, or review and land work Jules produced. Reach for this proactively when a task is self-contained, mechanical, and would burn significant Claude context — mass renames, dependency bumps, test backfill, lint cleanups, repetitive refactors across many files — even if the user did not explicitly ask to delegate it.
---

# Jules Orchestrator

Delegate work to Google Jules so Claude Code's usage budget goes to the things
only it can do: planning, judgment, review, and landing changes.

Jules is genuinely asynchronous. It clones the repo into its own VM, plans,
edits, runs commands, and opens a PR. That work costs zero Claude tokens. What
costs tokens is *your* orchestration around it — so keep that layer thin.

## The economics, stated plainly

Delegating is only a win if the round trip is cheaper than doing the task
directly. A Jules cycle costs roughly: one prompt to write, one dispatch call,
a small number of status checks, and a diff review. If reviewing the diff would
cost as much as writing the change, do it in Claude Code instead.

Two rules follow from this, and they matter more than anything else here:

- **Never poll in a loop from the agent side.** Sixty status checks is sixty
  tool calls of context. Use `watch`, which sleeps server-side inside a single
  bash call and returns only state transitions.
- **Batch the harvest.** Dispatch several tasks, then review them together.

## Setup preflight

Run once per environment, before anything else:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py sources
```

That surfaces the three things that can be wrong:

- `JULES_API_KEY` unset → see below.
- No sources listed → the repo has not been connected. The API cannot create
  sources; the repo must be connected through the Jules GitHub app in the web
  app first. This is a human step, so ask the user to do it.
- The repo you want is missing → same fix.

Sources are addressed as `sources/github-owner-repo`. The script also accepts
plain `owner/repo` and resolves it, so prefer that.

### Providing the key on Claude Code web

Cloud sessions read the key from an environment variable set on the cloud
environment: at claude.ai/code, the cloud icon above the message box → the
environment's settings gear → **Environment variables**, in `.env` format:

```
JULES_API_KEY=...
```

Four things to know, because each one costs a confused debugging round:

- Values are copied **once at session start**. Adding the variable does not
  affect a session already running — start a new one.
- Nothing from the user's `~/.claude/` reaches a cloud session. Only the repo
  contents and this field do.
- `jules.googleapis.com` is covered by `*.googleapis.com` on the default
  **Trusted** allowlist, so no Custom network configuration is needed.
- Anthropic's docs advise against putting credentials in this field, since
  cloud environments have no secrets store and anyone using the environment can
  read them. There is currently no alternative channel. Keep the key in a
  dedicated personal environment rather than a shared or default one, and never
  put it in an organization-shared environment, where every member can read it.

**Never write the key into the repo, a settings file, a commit, or a log line.**
If it appears in a chat transcript, in output, or in a file, say so plainly and
tell the user to rotate it at jules.google.com/settings. An account can hold
three keys at once, so a replacement can be created before the old one is
revoked, with no gap in service.

## Read both ceilings before promising anything

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py budget
```

```
daily     4/15 used in rolling 24h  (11 left, 9 spendable after 2 reserved)
slots     2/3 occupied  (1 free)
```

The default account has two independent limits: **3 concurrent** sessions and
**15 tasks per rolling 24 hours**. Rolling, not a midnight reset — capacity
returns gradually as old tasks age out, so "wait until tomorrow" is the wrong
mental model. `budget` derives both from the live session list rather than a
local counter, so it stays correct even when tasks were started from the Jules
web UI.

Two of the 15 are held back by default (`JULES_DAILY_RESERVE`) so a failed task
can be respawned without waiting on the window. Set it to 0 to use the full
allowance.

## Deciding to delegate

Claude Code exposes no API for remaining quota, but it does push the numbers to
the status line command, which receives `rate_limits.five_hour` and
`rate_limits.seven_day` on stdin as server-side used percentages. `usage_probe.py`
sits in that position, records each snapshot, and reports it on demand:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/usage_probe.py read
```

```
5h   23.5% used   resets in 2.0h
7d   41.2% used   resets in 55.6h
verdict: NORMAL (41%)
```

Verdicts are `NORMAL` below 60%, `DELEGATE` at 60%, and `RESERVE` at 80%, where
you stop dispatching and spend what remains reviewing and landing. Override with
`JULES_DELEGATE_AT` and `JULES_RESERVE_AT`. Reading costs nothing: the status
line runs locally and consumes no tokens.

Setup, in the repo's `.claude/settings.json` — project settings reach cloud
sessions, `~/.claude` does not:

```json
{"statusLine": {"type": "command",
                "command": "python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/usage_probe.py statusline",
                "refreshInterval": 30}}
```

The probe exits non-zero and reports `UNKNOWN` in two situations, and both mean
*measurement failed*, never *usage is low*: `rate_limits` only appears for
Claude.ai subscribers after the first API response of a session, and whether
status line commands run at all in Claude Code web cloud sessions is unverified.
If `read` still reports no snapshot after several turns, they don't run there.

**When the probe reports UNKNOWN, do not fabricate a quota number or claim to
have checked one.** Fall back to what is observable:

- The user says they are low, or asks to conserve — the strongest signal.
- Claude Code surfaced a rate-limit or approaching-limit warning in session.
- The session is already long and context-heavy, and the next task is large.
- The user set a budget mode for this session.

When the signal is indirect, say what you are reacting to and let the user
confirm: "This is a mechanical change across ~40 files — want me to hand it to
Jules instead of spending context on it?"

As limits get close, protect the ability to *finish*. Reviewing a diff, running
tests, and merging a PR all cost Claude tokens. Delegating work you then cannot
review just moves the bottleneck. Below roughly a fifth of your working budget,
stop dispatching new work and spend what remains landing what already came back.

## What Jules is good at

Delegate work that is self-contained and verifiable:

- Test backfill for an existing module
- Dependency bumps, deprecation fixes, lint and type-error cleanup
- Mechanical refactors: renames, signature changes, import restructuring
- Boilerplate: new endpoints matching an existing pattern, config scaffolding
- Documentation generated from code that already exists

Keep in Claude Code:

- Anything needing conversation with the user to pin down
- Architecture and design decisions
- Security-sensitive judgment calls
- Debugging that needs to see the running system
- Work touching code you are also editing right now — concurrent edits to the
  same files produce conflicting patches

## Writing the task prompt

Jules cannot ask a clarifying question and get a fast answer, so ambiguity
becomes a wasted task out of 15. Vague prompts are the most common cause of
failure. Write the prompt as a self-contained brief:

```
Add unit tests for src/auth/session_store.py.

Context: sessions are persisted to Redis; TTL logic lives in
expire_stale(). Tests use pytest with the fakeredis fixture already in
tests/conftest.py.

Do:
- cover create, fetch, expiry-boundary, and double-expire cases
- follow the table-driven style used in tests/test_token_store.py

Do not:
- change anything under src/, this is tests only
- add new dependencies

Acceptance: `pytest tests/test_session_store.py` passes and coverage of
session_store.py exceeds 80%.
```

The pieces that carry the weight: exact file paths, an explicit out-of-scope
list, and a command that decides success. Include the acceptance command
whenever one exists — Jules runs commands, and its output becomes your evidence
later.

## The dispatch loop

Plan while quota is healthy, then let the queue drain into slots as they free up.

**1. Queue the work.** Decompose into independent tasks — two Jules sessions
editing the same file will conflict.

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py queue add \
  --source owner/repo --title "Backfill session_store tests" \
  --prompt-file /tmp/task1.md
```

The queue lives in `.jules/queue.json` in the working tree. On a cloud runner
that gets a fresh checkout each session, commit it so the backlog survives.

**2. Dispatch into whatever is free.** This respects both ceilings and launches
at most as many as will fit:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py dispatch
```

**3. Wait cheaply — or better, don't wait.**

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py watch --deadline 480
```

With no ids it watches everything active, printing only transitions and exiting
as soon as all sessions are terminal.

Use `watch` only when a result is needed before anything else can proceed. Real
Jules tasks run for tens of minutes to hours — one observed session took over
five hours, and even a no-op question took 74 minutes. No `watch` call spans
that, and repeatedly re-issuing it to bridge the gap spends exactly the budget
this skill exists to protect. The default posture is asynchronous: dispatch,
tell the user what was sent, end the turn, and check `status` when they return.

**4. Harvest, then refill.** Review what came back (below), then `dispatch`
again to push the next queued items into the freed slots. That cycle is the
whole engine: dispatch → watch → harvest → dispatch.

## Harvesting results

For each finished session, gather evidence before touching the code:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py log <id>          # what happened
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py checks <id>       # commands Jules ran + exit codes
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py diff <id> --stat  # scope of the change
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py diff <id> --out /tmp/j.patch
```

`checks` is the important one and the easiest to skip. It reports the commands
Jules actually ran with their exit codes — real evidence, as opposed to Jules
asserting in prose that its change works.

**Expect it to come back empty, and treat that as the normal case.** Observed
against a live session: the transcript was full of Jules announcing build runs,
and the API recorded zero `bashOutput` artifacts for the entire session. Jules
narrating a passing build in `agentMessaged` is not the same as a recorded
command, and only the recorded command is evidence. When `checks` is empty, say
so plainly and verify the change yourself before landing it; never launder
Jules' prose claim into a statement that tests passed.

Sessions run with `AUTO_CREATE_PR`, and a PR appears in `outputs` **while the
session is still `IN_PROGRESS`** — observed live. So a PR link means work is
underway, not finished, and certainly not reviewed. Read the diff before
merging, and never merge on the strength of Jules' own summary.

Run `diff --stat` first, then compare the blast radius against the brief —
**and get the brief right before calling anything scope creep**:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py brief <id>
```

The full brief is the opening `prompt` **plus every follow-up the user sent
mid-session**, which arrive as `userMessaged` activities. Titles are worse than
useless here: they are generated once and never updated, so a session whose
scope was deliberately widened still carries the original narrow title.

This is not a corner case. A live session observed here was titled for warnings
in one named file, had an opening prompt scoped to that same file, and produced
a 29-file diff that never touched it — because the user had sent a follow-up
widening the task to four projects. Judged on title or prompt alone it looks
like a runaway agent; judged on the actual brief it did exactly as instructed.

So: `brief` first, `diff --stat` second, and only then raise scope concerns.
When files genuinely fall outside everything in the brief, say so — and when a
task reaches security-sensitive code, review it on its merits regardless of
whether the brief authorized it.

To apply a patch locally instead of going through the PR:

```bash
git apply --3way /tmp/j.patch
```

The patch is against `baseCommitId`, printed on stderr by `diff`. If the branch
has moved since, `--3way` gives a real merge attempt instead of a flat failure.

## Correcting work: two channels, neither costs a task

**Verified against a live account:** a session that received two follow-up
instructions still counted as a single task against the daily 15. Steering an
existing session is free; spawning a new one is not. Always prefer correcting in
place.

**Channel 1 — message the session directly.** Works while the session is active,
and lands as a `userMessaged` activity that Jules answers in its next activity:

```bash
python3 ${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py msg <id> "Tests look good, but expire_stale is untested at the TTL boundary. Add that case."
```

Use this for redirection while work is in flight — widening scope, correcting a
plan heading the wrong way, answering an `AWAITING_USER_FEEDBACK` block.

**A `COMPLETED` session can be revived this way too.** Verified live: messaging
a finished session moved it back to `IN_PROGRESS` and Jules resumed work, with
the daily count unchanged at 1/15 throughout. It did take a concurrency slot.

That combination is the single best lever on the daily budget. Every completed
session is a free re-entry point that still holds its full context, so
post-merge follow-ups, review fixes, and "one more thing" requests should go
back into the originating session rather than spending one of the 15 on a fresh
task that has to rediscover the codebase. The price is a slot, not a task, so it
competes with dispatching — check `budget` before reviving during a busy stretch.

Two timing traps, both measured:

- **An empty 200 means recorded, not accepted.** The `userMessaged` activity
  appears immediately while `state` still reads `COMPLETED`; the flip to
  `IN_PROGRESS` lagged 60-80 seconds. Polling once right after `msg` reads as
  failure when nothing is wrong.
- **Budget in tens of minutes, not minutes.** A measured round trip on a revived
  session: first progress activity at ~4 minutes, substantive reply at **~74
  minutes** — for a question that required no code changes. `watch` cannot span
  that in one bash call, so do not try. Fire the message, go do other work, and
  check back with a single `log` or `status` later. Synchronous waiting on Jules
  is the most expensive mistake available here: it burns Claude tokens polling
  for an hour to save nothing.
- **The API does not report every block.** A session older than about a month
  showed as locked in the Jules web UI, yet `sendMessage` returned a clean 200
  and the state still changed. Nothing in the response mentioned the lock. The
  only reliable confirmation that a message landed is a new agent activity, so
  confirm by polling rather than by trusting the status code.

**Channel 2 — comment on the pull request.** Jules monitors the PRs it opens,
reacts with an eye emoji to comments it has read, and pushes a follow-up commit
to the same branch. Cloud sessions have built-in GitHub tools that post comments
with no setup.

This is the channel that still works after a session goes `COMPLETED` and can no
longer be messaged, so it is how work continues on a branch whose session has
closed. Three things govern whether a comment lands:

- **Reactive Mode**, toggled in the Jules UI under Pull Request settings. When
  on, Jules acts only on comments that explicitly mention `@jules`. Leaving it
  on is the safer default for automated workflows — it stops Jules reacting to
  every passing remark. Mention `@jules` explicitly either way; it costs nothing
  and works in both modes.
- **Identity.** Jules acts only on instructions from the user who triggered the
  task. Cloud sessions post through a proxy carrying the user's real GitHub
  credentials, so comments arrive as them and Jules responds. Comments posted
  under a separate bot identity are likely to be ignored.
- **Loops.** Jules pushing a commit can trigger whatever watches the branch,
  which can comment again. Never set up an unattended comment-on-every-push
  cycle, and gate any automation on the commit author not being Jules' bot.

State the request plainly and scoped to that branch, exactly as in a session
message. Whether a PR-comment round trip consumes one of the daily 15 is not
documented — check `budget` before and after the first time.

## When things go wrong

- **`FAILED`** — read the reason with `log <id>` and check `checks <id>` for the
  failing command. Broken environment setup and unresolvable dependencies are
  the usual causes. Fix the brief before respawning; the same prompt fails the
  same way and costs another task.
- **`AWAITING_USER_FEEDBACK`** — Jules is blocked on a question and is holding a
  slot while it waits. Answer with `msg`, or delete the session to reclaim the
  slot.
- **Slots full, queue backed up** — expected under normal load. Report it and
  wait; do not switch to doing the queued work in Claude Code, since conserving
  that budget is the entire point.
- **Daily budget exhausted** — capacity returns as tasks age out of the rolling
  window. `budget` shows what is left; the earliest rollover time appears when a
  dispatch is refused.
- **An HTTP error** — the script prints the API's response body verbatim.
  Report what it actually said. The quota-exceeded response shape is not
  documented, so the response itself is the only reliable source.

## Honest limits

Worth saying out loud rather than papering over:

- Remaining Claude quota cannot be read programmatically.
- Whether `AWAITING_*` and `PAUSED` sessions occupy a concurrency slot is not
  documented. They are counted as occupying, which risks under-filling rather
  than hitting an error.
- The API is alpha (`v1alpha`) and Google may change it without notice. If a
  call starts failing in a new way, check the response body before assuming the
  script is wrong.

## Command reference

Full API details, response shapes, and field paths are in
`references/api.md` — read it when you need something the script does not
already wrap, such as a raw response or an undocumented parameter.

| Command | Purpose |
|---|---|
| `budget` | Daily window and free slots |
| `sources` | Connected repos and their branches |
| `create` | Start a session immediately |
| `status [ids]` | State of given sessions, or all active |
| `log <id>` | Activity timeline (`--full` for plans and long messages) |
| `diff <id>` | Unified patch (`--stat`, `--out FILE`, `--all`) |
| `checks <id>` | Commands Jules ran, with exit codes |
| `msg <id> <text>` | Follow-up into a live session |
| `approve <id>` | Approve a plan (only if created with `--require-approval`) |
| `watch [ids]` | Block server-side until sessions finish |
| `queue add\|list\|remove\|clear` | Manage the local backlog |
| `dispatch` | Fill free slots from the queue |

`usage_probe.py read` reports Claude Code quota; `usage_probe.py statusline` is
the status line hook that feeds it.

`--branch` defaults to the repository's actual default branch, resolved from the
API. Don't assume `main`: real repos in this org default to `master`.

Environment: `JULES_API_KEY` (required), `JULES_DAILY_LIMIT` (15),
`JULES_CONCURRENT_LIMIT` (3), `JULES_DAILY_RESERVE` (2), `JULES_QUEUE`
(`.jules/queue.json`), `JULES_DELEGATE_AT` (60), `JULES_RESERVE_AT` (80),
`CLAUDE_USAGE_SNAPSHOT` (`/tmp/claude_usage.json`).
