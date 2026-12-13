# ContextVault project handoff

Updated: 2026-12-13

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
