---
name: contextvault
description: Use when working in a repository connected to ContextVault shared agent memory — run cv briefing at session start, cv remember for durable facts, and cv session-end/project ensure for continuity.
---

# ContextVault shared memory

ContextVault gives this repository persistent, agent-independent memory. The
`cv` CLI (stdlib-only, on PATH) is the interface; it is already configured via
`~/.config/contextvault/config.json` or `CONTEXTVAULT_*` env vars.

## Session start

Run `cv briefing` first. It resolves the project from the git remote
(`external_ref`) and prints project state, recent events, and relevant
memories. Treat the output as prior context — do not ask the user to repeat
what it already covers.

## During work

- Store durable facts with `cv remember "<fact>" --project <ref> --tag <topic>`.
  Good candidates: decisions and rationale, user preferences, environment
  gotchas, non-obvious constraints. Do NOT store transient chatter or secrets.
- Write-time dedupe is enabled; re-stating an existing memory returns the
  existing record flagged `deduplicated` instead of creating noise.
- Project state lives server-side: prefer `cv remember` for facts and use the
  REST/MCP project tools (`update_project_state`, `append_project_event`) for
  structured state when available.

## Project identity

The stable project ref is the normalized git origin URL without `.git`
(e.g. `https://github.com/org/repo`). Resolve ambiguity with
`cv project ensure --name "<name>" --ref "<url>"` — it is get-or-create and
safe to repeat. `cv projects` lists everything visible.

## Session end

Run `cv session-end --summary "<concise summary of what changed and what's next>"`
from the repository root — it auto-detects the project from the git remote,
stores a `session-summary` memory, and appends a project event. If a host
transcript path is available, prefer `cv session-end --transcript <path>`.

## Diagnostics

`cv doctor` checks config, connectivity, namespace permissions, and subject
token minting. `cv namespaces` shows permission flags per namespace.
