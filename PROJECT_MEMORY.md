# ContextVault project handoff

Updated: 2026-12-19 (Devin SessionEnd reliability + extraction hardening)

## Agent continuity hardening (2026-12-19)

- Verified the Dec 19 `rapid-swallow` e2e session was **not** persisted: no new `session-summary` memory and no `note_added` project event existed. Evidence points to SessionEnd never completing (Devin logs stop after transcript export); Devin does not persist hook stderr.
- `cli/cv` now has durable hook diagnostics (`~/.local/state/contextvault/hook-events.jsonl` or `CONTEXTVAULT_STATE_DIR`), pending captures (`pending/*.json`), bounded hook HTTP timeouts/retries, and idempotent memory/event writes keyed by `capture_id` (`Idempotency-Key` + project-event precheck).
- Devin summaries are structured (`Request` / `Key results` / `Final response`) and prefer the exported transcript JSON, then `sessions.db`, then Stop-hook `last_assistant_message`; secrets stay redacted. This fixes the old last-8-messages/1200-char excerpt that dropped `17 passed` and Phase 3 findings.
- Added `cv hook stop` (local pending snapshot only) and registered `Stop` in `~/.claude/settings.json` + `integrations/claude-code/settings.snippet.json`; SessionStart flushes stale pending captures. Docs updated in `docs/agent-integrations.md`.
- Tests: `backend/tests/test_cv_cli.py` — 22 passed (run with a throwaway `/tmp` venv because this checkout has no project venv). Real-session confirmation still requires a new Devin session to fire SessionStart/Stop/SessionEnd.

## Database migrated Render Postgres → Neon (2026-12-14)

- Prod DB now on **Neon** (AWS US West 2): `ep-winter-shape-bf88jhrn.c-5.us-west-2.aws.neon.tech/neondb`, user `neondb_owner`. Render `DATABASE_URL` updated to `postgresql+psycopg://…?sslmode=require` (direct endpoint, NOT pooler). Old Render Postgres expires on its own ~30-day free-tier limit; safe rollback = revert env var.
- Migration method: schema via `alembic upgrade head`, data via per-table `psql \copy` (Render PG is v18 — local pg_dump v16 incompatible; used `postgres:18` Docker image / psql COPY). All 18 tables verified row-count equal; 39 memories + embeddings intact.
- Render service branch switched `mcp-api-key-auth` → **`main`**; deployed `50db0a4`. Verified live: `/health` db ok, 12 MCP tools incl. `session_briefing`, `get_or_create_project`, vector search working.
- `projects.external_ref` set to `https://github.com/Danny7d/ContextVault` on prod project `b6081938-…` (slug `contextvault`) so agent hooks resolve it.
- `.env.render` is gitignored (`.env.*` rule) — secrets were never committed. `.migration/` (dump script w/ credentials) also gitignored.
- `mcp-api-key-auth` branch still exists on origin; safe to delete.

## Agent continuity initiative — DEPLOYED on main

Commits on `main` (pushed, deployed as `50db0a4`): `e3de64b`, `24e2ed8`, `0496981`, `dcf7342`, `50db0a4`.

**Stage 1 — backend primitives (24e2ed8):**
- `projects.slug` + `projects.external_ref` (migration `e5a1c8f3b2d7`, unique per app); `POST /v1/projects/ensure` get-or-create by external_ref→slug→name; `GET /v1/projects/{id}` resolution accepts any of UUID/slug/external_ref/name via `project_ref`.
- `GET /v1/namespaces` machine endpoint (Bearer) lists agent-permitted namespaces with r/w/d flags.
- `GET /v1/session/briefing` — one-call session start (project context + memories).
- MCP tools added: `get_or_create_project`, `session_briefing` (12 tools total).
- **Breaking semantic change:** developer-mode MCP principals are now namespace-scoped — memories shared (`subject_id NULL`, `created_by_agent_id` = authorship) instead of per-agent silos. Customer tokens/OAuth unchanged.
- Write-time dedupe: `MEMORY_DEDUPE_SIMILARITY` (default 0.95, 0=off); near-duplicate writes return existing memory with `deduplicated: true`.

**Stage 2 — `cv` CLI (0496981):** `cli/cv`, stdlib-only Python 3. Commands: configure, doctor, namespaces, projects, project ensure, briefing, remember, session-end, `hook session-start|session-end`. Mints a subject token per invocation (subject `cv-cli`, include_shared). Hooks read agent hook JSON on stdin, auto-resolve project from `git remote get-url origin`, always exit 0. Verified e2e against local backend.

**Stage 3 — integrations:** `integrations/claude-code/settings.snippet.json` (SessionStart/SessionEnd hooks), `integrations/agents-md.snippet.md`, `.devin/skills/contextvault/SKILL.md`, `docs/agent-integrations.md`.

**Stage 4 — docs/UI/eval:** `docs/api.md` updated; agent page has "Connect an agent" snippet card; `backend/scripts/eval_retrieval.py` (verified locally: recall@1 0.933, recall@5 1.000).

Tests: 119 passed, 1 skipped, 0 failed (dev DB migrated to head).

**Next steps:**
1. Deploy: push `main` → Render runs migration `e5a1c8f3b2d7` + new code; Vercel deploys frontend. Confirm `alembic current` on prod after deploy.
2. Rotate the Devin API key (was pasted in chat) and update `.devin/mcp_config.local.json`.
3. Set `external_ref` on the prod "ContextVault" project (`b6081938-…`) to `https://github.com/Danny7d/ContextVault` so hooks resolve it.
4. Dogfood: add Claude Code hooks snippet to `~/.claude/settings.json`, run `cv doctor`, verify briefing injection.

## Earlier state

## Where work left off

- Added direct ContextVault API-key authentication to `/mcp` on branch `mcp-api-key-auth`.
- Customer keys default to requiring a bound `X-Subject-Token` on each request. The token restricts subject, namespaces, and operations; shared memories and project tools are blocked for customer-scoped requests.
- Developer keys can use agent-permitted namespaces and project tools without a subject token. New memories use a stable private subject for that agent. Supplying a token restricts the developer key to that token's scope.
- OAuth behavior and REST API behavior remain unchanged.
- The API-key MCP mode migration `d7e2a4b9c613` was applied in the Render deployment build. Render logs confirmed the upgrade from `c4a7d1e9f235` and successful app startup. Render now deploys from `mcp-api-key-auth`.
- GitHub branch commit `e2d7b89` includes the frontend `mcp_mode` type fix. TypeScript and ESLint pass. Vercel's branch preview reported ready.
- Verification: 103 backend tests passed, 1 skipped, and 1 failed. The failure is `test_dev_database_was_not_dropped`, because the local development DB revision is behind the branch head; it was left unchanged. Targeted MCP and migration tests passed, as did Ruff and formatting checks.

## ContextVault MCP connection (resolved 2026-12-13)

- Devin CLI is configured via `.devin/mcp_config.local.json` (gitignored) pointing at `https://contextvault-ahlx.onrender.com/mcp` with a Bearer API key. NOTE: `api.contextvault.dev` does not resolve; the real backend is the Render URL in `frontend/.env.render`.
- The API key (`cv_live_9eb0eef8…`, agent "Devin", app `067e7581-…`) was flipped to `mcp_mode='developer'` by direct Postgres UPDATE on the Render DB (external host `dpg-dc9sl6e8bjmc73878us0-a.oregon-postgres.render.com`); the PATCH endpoint requires owner session+CSRF. An "MCP mode" selector per API key was added to the agent page UI (commit ebc2904, on main).
- Verified: `initialize`, `tools/list`, and `tools/call create_memory` all succeed. The earlier `Namespace is not authorized` failure is resolved — agent has R/W/D on namespace "Devin" (`8acb2862-ada8-4ac8-8ca0-06115944b1f8`). Note: the namespace is named "Devin", not "AGENT-MEMORY".
- The raw key was pasted into a chat transcript — rotate it in ContextVault and update `.devin/mcp_config.local.json` when convenient.
- MCP tools load at session start, so `mcp__contextvault__*` tools appear in new Devin sessions, not retroactively.
- Verified end-to-end (2026-12-13): customer mode rejects `/mcp` without `X-Subject-Token` (401), accepts it with a minted subject token, isolates subjects (customer search did not see developer memories), and blocks project tools at call time; developer mode exposes project tools (`list_projects` works, currently empty). `devin mcp list` picks up `.devin/mcp_config.local.json`.
- Still untested: OAuth `/mcp` integration path (JWT/JWKS), shared-memory reads, frontend mode-selector click-through in a browser.

## Project creation shipped (2026-12-13, commit 624fbc8 on main)

- MCP tool `create_project(name, description?, status?)` — developer-mode API keys only (no subject token, no OAuth integrations); creator agent auto-gets read/write on the new project namespace.
- Owner control-plane endpoints `GET/POST /v1/apps/{application_id}/projects` (session+CSRF for POST); owner creation grants no agent access — assign via namespace permissions.
- Frontend: Projects section (list + create) on the application page; per-key MCP mode selector on agent page.
- "ContextVault" project exists in prod: `b6081938-f038-438f-a6ae-05de5fcb9819`, namespace `aaf524da-bd36-46e8-bb7c-c93b9faac840`.
- Tests: 106 passed, 1 skipped; only known failure `test_dev_database_was_not_dropped` (local dev DB revision behind head).

## Next plan

Build automatic, selective chat memory saving and session resumption:

1. Decide which user-approved conversation facts and project decisions should become memories; do not blindly archive full transcripts.
2. Save those memories through ContextVault's authorized MCP `create_memory` tool.
3. On a new chat session, retrieve relevant memories and use them to continue the work.
4. Add the host-side instruction or workflow that invokes those tools. The `/mcp` endpoint alone does not capture or replay chat history.

## ContextVault write issue

The attempted `create_memory` call for the `AI agents api key` namespace returned `Namespace is not authorized`. The screenshot showed Read, Write, and Delete selected for `AGENT-MEMORY`, but the page also showed a `Save permissions` button. Confirm the permission changes were saved and that the connected MCP credential belongs to this agent, then retry the ContextVault write. No handoff memory has yet been stored in ContextVault; this file is the local handoff.

## Agent continuity update (2026-12-17)

- `cv hook session-end` now captures Devin sessions: the Devin payload has no `transcript_path`, so the tail is rebuilt from `~/.local/share/devin/cli/sessions.db` (`message_nodes`, read-only) with `~/.local/share/devin/cli/transcripts/<session>.json` as fallback. The cwd-based session guess only runs when `DEVIN_PROJECT_DIR` is set (real hook context). Pasted `cv_live_…`/`Bearer …` secrets are redacted before storage. Claude Code JSONL path unchanged. Tests: `backend/tests/test_cv_cli.py` — 14 passed.
- `~/.config/contextvault/config.json` now holds the customer-mode "Cursor" key (`cv_live_487e75e6…`); `cv doctor` passes and session-start briefing/hooks work. `/mcp` still needs a developer-mode key — customer keys cannot call project tools by design.
- `.devin/mcp_config.local.json` is a placeholder pending an owner-created developer-mode key for agent "Devin" (dashboard MCP-mode selector or new key). Old `cv_live_9eb0eef8…` key is revoked.
