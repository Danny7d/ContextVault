# Agent Integrations

ContextVault connects AI agents to shared, persistent memory two ways:

1. **MCP** (`/mcp`) — tool calls for memory/project CRUD inside agents that
   speak MCP (Claude Code, Devin, Cursor, etc.).
2. **`cv` CLI** (`cli/cv`) — session lifecycle: briefing at session start,
   transcript-tail capture at session end, project get-or-create. Drives
   agent hooks and `AGENTS.md` instructions for agents without MCP.

Both surfaces share the same API key and the same namespace permission model.

## Quickstart

```bash
# 1. Put cv on PATH (once per machine)
ln -sf /path/to/contextvault/cli/cv ~/.local/bin/cv

# 2. Configure credentials (writes ~/.config/contextvault/config.json, mode 600)
cv configure --api-key cv_live_... --url https://contextvault-ahlx.onrender.com

# 3. Verify
cv doctor
```

`cv` is a single stdlib-only Python 3 file — no pip install, no dependencies.
Any `python3` ≥ 3.9 can run it directly (`python3 cli/cv ...`).

Credentials can also come from env vars, which override the config file:

| Variable | Purpose |
| --- | --- |
| `CONTEXTVAULT_API_KEY` | `cv_live_...` agent API key (required) |
| `CONTEXTVAULT_URL` | Backend base URL (default: production Render URL) |
| `CONTEXTVAULT_SUBJECT_ID` | Subject identity for memory writes (default `cv-cli`) |
| `CONTEXTVAULT_PROJECT_REF` | Force project resolution (skips git remote detection) |
| `CONTEXTVAULT_NAMESPACE` | Fallback namespace (slug/name/UUID) for session-end when no project resolves |
| `CONTEXTVAULT_STATE_DIR` | Override local hook state dir (default `~/.local/state/contextvault`) |
| `CONTEXTVAULT_PENDING_MIN_AGE_SECONDS` | Min age before SessionStart flushes a Stop-only pending capture (default `60`) |

All CLI agents sharing an API key's app write memories under the same
`subject_id` (`cv-cli` by default) with `include_shared`, so memories are
visible across agents and across MCP developer-mode sessions.

## Commands

| Command | What it does |
| --- | --- |
| `cv doctor` | Config, connectivity, namespace, and token-mint checks |
| `cv namespaces` | List namespaces with r/w/d permission flags |
| `cv projects` | List projects visible to the agent |
| `cv project ensure --name N --ref URL [--slug S]` | Get-or-create project by external_ref → slug → name |
| `cv briefing [--project REF] [--query Q] [--limit N]` | One-call session context: project state + events + memories |
| `cv remember "text" [--project REF\|--namespace NS] [--tag T]` | Store a memory (`-` reads stdin); server dedupes near-identical writes |
| `cv session-end --transcript PATH\|--summary TEXT [--project REF]` | Store session summary memory + project event |
| `cv hook session-start` / `cv hook session-end` / `cv hook stop` | Agent-hook entry points; read hook JSON on stdin, auto-resolve project from git remote, always exit 0 |

Every command accepts `--json` where machine-readable output helps.

## Project identity

Projects are matched across agents by `external_ref` — use the normalized git
origin URL **without** `.git` (`https://github.com/org/repo`). `cv` detects
this automatically from `git remote get-url origin` and tolerates `.git`
suffix and `git@` vs `https` variants when resolving. `cv project ensure` is
idempotent: every agent converges on the same project without coordination.

## Claude Code

Merge `integrations/claude-code/settings.snippet.json` into
`.claude/settings.json` (project) or `~/.claude/settings.json` (user):

- **SessionStart** hook stdout is injected into the agent's context — the
  briefing appears before the agent does anything else.
- **SessionEnd** hook receives `transcript_path` in its stdin JSON; `cv`
  builds a structured summary (request, key results such as test output, and
  the final response), stores a `session-summary` memory, and appends a
  `note_added` project event.
- **Stop** hook performs no network writes; it only refreshes a local pending
  capture under `CONTEXTVAULT_STATE_DIR` so a missed/failed SessionEnd can be
  retried idempotently by the next SessionStart/SessionEnd.

Hook diagnostics are appended to `$CONTEXTVAULT_STATE_DIR/hook-events.jsonl`
(default `~/.local/state/contextvault/hook-events.jsonl`) with timestamps,
session IDs, project/namespace resolution, extraction source, HTTP results,
and failures. Pending captures live in `$CONTEXTVAULT_STATE_DIR/pending/` and
carry a stable `capture_id` used for memory `Idempotency-Key` headers and
project-event dedupe checks.

All hooks resolve the project from the repo's git remote and degrade
gracefully (stderr note, exit 0) when ContextVault is unreachable.

## Codex / generic agents

Append `integrations/agents-md.snippet.md` to the repo's `AGENTS.md` (or the
global `~/.codex/AGENTS.md`). It instructs the agent to run `cv briefing` at
session start, `cv remember` for durable facts, and `cv session-end` at
session end.

## Devin

This repository ships `.devin/skills/contextvault/SKILL.md` — invoke it (or
let it auto-trigger) and follow the `cv` workflow. For MCP tool access
instead of/alongside the CLI, configure `.devin/mcp_config.local.json` (see
`docs/api.md` for the MCP endpoint and auth modes).

## Security notes

- `cv` never persists subject tokens; it mints a short-lived (1h) token per
  invocation via `POST /v1/subject-tokens`, scoped to namespaces the agent
  can read/write, with `include_shared` so shared memories are visible.
- Memory writes carry `subject_id = cv-cli` (override with
  `CONTEXTVAULT_SUBJECT_ID`); reads also include `subject_id NULL` shared
  memories written by MCP developer-mode agents.
- The config file is written `0600`. Do not commit it.
- Hooks always exit 0 on failure — ContextVault outages cannot wedge an
  agent session.
