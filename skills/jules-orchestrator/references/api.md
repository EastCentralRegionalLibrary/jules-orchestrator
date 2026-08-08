# Jules REST API (v1alpha) — reference

Verified against jules.google/docs/api/reference on 2026-08-07. The API is in
alpha; Google states specifications and keys may change before stabilization.

## Contents

- [Basics](#basics)
- [Sources](#sources)
- [Sessions](#sessions)
- [Activities](#activities)
- [Artifacts](#artifacts)
- [Session states](#session-states)
- [Limits](#limits)
- [Known unknowns](#known-unknowns)

## Basics

Base URL: `https://jules.googleapis.com/v1alpha`

Network: `jules.googleapis.com` is matched by `*.googleapis.com`, which is on
Claude Code's default **Trusted** allowlist for cloud sessions. No custom
network configuration is required.

Auth: `x-goog-api-key: $JULES_API_KEY` on every request. **Not** an
`Authorization: Bearer` header — Bearer will fail. Keys are created in the Jules
web app under Settings → API Key, max 3 per account. Publicly exposed keys are
auto-disabled.

Resource model: **Source** (a connected repo) → **Session** (a unit of work,
initiated with a prompt against a source) → **Activity** (an event inside a
session, which may carry artifacts).

One session = one task against the daily allowance.

## Sources

A source is a GitHub repo connected to Jules. **The API is read-only for
sources** — connecting a repo requires installing the Jules GitHub app through
the web app first.

```
GET /v1alpha/sources?pageSize=100
GET /v1alpha/sources/{sourceId}
```

`filter` accepts an AIP-160 expression, e.g.
`name=sources/source1 OR name=sources/source2` (URL-encoded).

Response shape:

```json
{"sources": [{
  "name": "sources/github-myorg-myrepo",
  "id": "github-myorg-myrepo",
  "githubRepo": {
    "owner": "myorg", "repo": "myrepo", "isPrivate": false,
    "defaultBranch": {"displayName": "main"},
    "branches": [{"displayName": "main"}, {"displayName": "develop"}]
  }
}], "nextPageToken": "..."}
```

**The published naming convention is wrong.** The docs show
`sources/github-myorg-myrepo`; the live API returns slash-separated names:

```
sources/github/EastCentralRegionalLibrary/passcore
```

Never construct a source name. Always resolve it from `ListSources` by matching
`githubRepo.owner` and `githubRepo.repo`, and use the returned `name` verbatim.

Read `defaultBranch.displayName` too rather than assuming `main` — real repos
often default to `master`, and `startingBranch` is required. Some sources return
an empty `branches` list and no `defaultBranch` at all.

## Sessions

### Create

```
POST /v1alpha/sessions
```

| Field | Type | Notes |
|---|---|---|
| `prompt` | string, required | The task description |
| `title` | string | Generated if omitted |
| `sourceContext.source` | string, required | `sources/{source}` |
| `sourceContext.githubRepoContext.startingBranch` | string, required | Branch to start from |
| `requirePlanApproval` | boolean, input only | If true, plan waits for `:approvePlan`. Omit to auto-approve |
| `automationMode` | enum, input only | `AUTO_CREATE_PR` opens a PR when changes are ready; default `AUTOMATION_MODE_UNSPECIFIED` does not |

```bash
curl -X POST 'https://jules.googleapis.com/v1alpha/sessions' \
  -H "x-goog-api-key: $JULES_API_KEY" -H 'Content-Type: application/json' \
  -d '{
    "prompt": "Add unit tests for the auth module",
    "title": "Auth tests",
    "sourceContext": {
      "source": "sources/github-myorg-myrepo",
      "githubRepoContext": {"startingBranch": "main"}
    },
    "automationMode": "AUTO_CREATE_PR"
  }'
```

### Read, delete, steer

```
GET    /v1alpha/sessions?pageSize=100&pageToken=...   # 1-100, default 30
GET    /v1alpha/sessions/{sessionId}
DELETE /v1alpha/sessions/{sessionId}
POST   /v1alpha/sessions/{sessionId}:sendMessage      # {"prompt": "..."}
POST   /v1alpha/sessions/{sessionId}:approvePlan      # {}
```

`sendMessage` and `approvePlan` both return empty bodies on success. Jules'
reply to a message arrives as a later activity, not in the response.

**`sendMessage` works on `COMPLETED` sessions** and moves them back to
`IN_PROGRESS` (verified live). This consumes a concurrency slot but not a daily
task. The state change lags the call by roughly 60-80 seconds and the first
agent reply can take 4-5 minutes.

The empty 200 is not an acknowledgement that Jules will act. A session locked in
the web UI for age (about a month) still returned 200, and the response carried
no indication of the lock. Confirm delivery by polling for a new activity.

Session response:

```json
{
  "name": "sessions/1234567", "id": "abc123",
  "prompt": "...", "title": "...", "state": "COMPLETED",
  "url": "https://jules.google.com/session/abc123",
  "createTime": "2024-01-15T10:30:00Z",
  "updateTime": "2024-01-15T11:45:00Z",
  "outputs": [{"pullRequest": {
    "url": "https://github.com/myorg/myrepo/pull/42",
    "title": "...", "description": "..."
  }}]
}
```

Note `name` and `id` carry different values in the published examples.
**Verified live: the identifier from `name` is the one path parameters accept.**

`outputs` is populated before the session reaches a terminal state — a PR URL
appears while the session is still `IN_PROGRESS`. Never treat a PR link as a
completion signal.

## Activities

```
GET /v1alpha/sessions/{sessionId}/activities?pageSize=100   # 1-100, default 50
GET /v1alpha/sessions/{sessionId}/activities/{activityId}
```

Every activity has `name`, `id`, `originator` (`user` | `agent` | `system`),
`description`, `createTime`, optional `artifacts[]`, and **exactly one** event
field:

| Field | Payload |
|---|---|
| `planGenerated` | `plan.steps[]` with `id`, `index`, `title`, `description` |
| `planApproved` | `planId` |
| `userMessaged` | `userMessage` -- follow-up instructions sent after the opening prompt. Reconstruct a session's true brief from `prompt` plus every one of these; scope is routinely widened mid-session and `title` is never updated to match |
| `agentMessaged` | `agentMessage` |
| `progressUpdated` | `title`, `description` |
| `sessionCompleted` | `{}` |
| `sessionFailed` | `reason` |

Timestamps may carry fractional seconds (`2026-01-17T00:03:53.137240Z`), which
breaks naive ISO-8601 parsers — strip the fraction before parsing.

Ordering is not documented. Sort by `createTime` rather than trusting return
order.

## Artifacts

An artifact carries exactly one of:

```json
{"changeSet": {
  "source": "sources/github-myorg-myrepo",
  "gitPatch": {
    "baseCommitId": "a1b2c3d4e5f6",
    "unidiffPatch": "diff --git a/src/auth.js b/src/auth.js\n...",
    "suggestedCommitMessage": "Add authentication tests"
  }}}

{"bashOutput": {"command": "npm test", "output": "...", "exitCode": 0}}

{"media": {"mimeType": "image/png", "data": "<base64>"}}
```

`unidiffPatch` is a standard unified diff — apply with `git apply`, against
`baseCommitId`. A session may emit several changeSets; the last is the current
state of the work.

`bashOutput.output` is combined stdout and stderr. This is the only machine-
checkable evidence that Jules verified its own change.

**Observed live: a session may record no `bashOutput` artifacts at all**, even
while its `agentMessaged` transcript repeatedly announces build runs. Absence of
`bashOutput` is common and means the work is unverified, not that it passed.

`progressUpdated.title` is frequently an empty string in practice; fall back to
`description`, then to the activity's own `description`.

## Session states

| State | Meaning |
|---|---|
| `STATE_UNSPECIFIED` | Unspecified |
| `QUEUED` | Waiting to be processed |
| `PLANNING` | Analyzing the task, building a plan |
| `AWAITING_PLAN_APPROVAL` | Plan ready, waiting on `:approvePlan` |
| `AWAITING_USER_FEEDBACK` | Blocked on a question |
| `IN_PROGRESS` | Actively working |
| `PAUSED` | Paused |
| `COMPLETED` | Finished successfully |
| `FAILED` | Did not complete |

Terminal: `COMPLETED`, `FAILED`.

## Limits

| Plan | Daily tasks (rolling 24h) | Concurrent | Model |
|---|---|---|---|
| Jules (free) | 15 | 3 | Gemini 2.5 Pro |
| Jules in Pro | 100 | 15 | Latest (Gemini 3 Pro) |
| Jules in Ultra | 300 | 60 | Priority access to latest |

The daily window is rolling, not a fixed daily reset. At the limit, new task
creation is blocked while existing tasks stay readable and manageable. Paid
tiers come via Google AI plans and are currently limited to individual
`@gmail.com` accounts. Limits are not pooled across a family plan.

## Known unknowns

Verify empirically rather than assuming:

- Whether `AWAITING_*` and `PAUSED` sessions hold a concurrency slot.
- Whether `sendMessage` on a live session consumes another of the daily 15.
- Whether status line commands (and therefore rate-limit data) run in Claude
  Code web cloud sessions.
  (A session is the documented unit of work, so it likely does not — check by
  comparing session counts before and after.)
- The response shape when the quota is exceeded.
- Whether `DELETE` on a session immediately frees a concurrency slot.
- The `activities` docs show a `createTime` query parameter in one example with
  no accompanying description; its filtering semantics are unspecified.

## GitHub PR channel

Jules watches the pull requests it opens: it reacts to comments it has read,
targets feedback directed at it, and pushes follow-up commits to the same
branch. This is outside the REST API but is the only way to continue work on a
branch whose session has reached a terminal state.

- **Reactive Mode** (Jules UI, Pull Request settings) restricts Jules to
  comments that explicitly mention `@jules`. Mention it regardless.
- Jules acts only on instructions from the user who triggered the task, so the
  commenting identity must match that user.
- Guard automation against loops with a check on the commit author, since Jules
  pushes commits as its own bot account.

## Other surfaces

Beyond the REST API there is a CLI (Jules Tools) and a Gemini CLI extension.
This skill deliberately uses plain HTTP so it has no install step and no
dependency beyond Python 3 stdlib.
