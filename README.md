# jules-orchestrator

A Claude Code plugin for delegating coding work to [Google Jules](https://jules.google.com),
an asynchronous agent that clones a repo into its own cloud VM, plans, edits, runs commands,
and opens a pull request.

Jules work costs zero Claude tokens. What costs tokens is the orchestration around it, so
this plugin keeps that layer thin: batch dispatch, server-side waiting instead of polling
loops, and a single harvest step.

## Install

```bash
claude plugin marketplace add EastCentralRegionalLibrary/jules-orchestrator
claude plugin install jules-orchestrator@jules-orchestrator
```

## Configure

The plugin needs a Jules API key. Create one at `jules.google.com/settings` (max 3 per
account), then make it available one of two ways:

```bash
# Option 1 - environment variable (preferred)
export JULES_API_KEY='...'

# Option 2 - key file, read only if the variable is unset
install -m 0600 /dev/null ~/.claude/jules-api-key
printf '%s' '...' > ~/.claude/jules-api-key
```

The key is never passed as a command-line argument, so it does not appear in `ps` output or
shell history. **Never commit it.** `.gitignore` blocks `jules-api-key` and `*.key`
defensively.

Confirm the setup before relying on it:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/skills/jules-orchestrator/scripts/jules.py" sources
```

That surfaces the two things that are usually wrong: an unset key, or a repo that has not
been connected to Jules. Connecting a repo requires installing the Jules GitHub app through
the web app — the API is read-only for sources and cannot do it for you.

## Layout

```
.claude-plugin/
  marketplace.json      marketplace manifest
  plugin.json           plugin manifest
skills/
  jules-orchestrator/
    SKILL.md            delegation strategy and command reference
    references/api.md   Jules REST API (v1alpha) reference
    scripts/
      jules.py          API client
      usage_probe.py    Anthropic usage reader (see Known issues)
bin/
  jules                 convenience wrapper around jules.py
```

`SKILL.md` refers to the client through `${CLAUDE_PLUGIN_ROOT}`, which Claude Code sets to
the installed plugin root. Do not hardcode paths under `~/.claude/skills/` — the plugin does
not live there.

## Known issues

- **`usage_probe.py` status line is unverified.** It is intended as a `statusLine` command,
  but the status line does not execute in Claude Code on the web, so the probe never runs
  there. Treat the remaining-usage readout as unavailable in that environment.
- **Only one `statusLine` may be configured.** Claude Code's `statusLine` setting is a
  single object, not a list. If another plugin already provides one, they conflict — combine
  them in a single wrapper script rather than expecting both to appear.

## Networking

The client contacts exactly one host, `https://jules.googleapis.com/v1alpha`, and
authenticates with an `x-goog-api-key` header. `jules.googleapis.com` matches
`*.googleapis.com`, which is on Claude Code's default Trusted allowlist for cloud sessions,
so no custom network configuration is required.
