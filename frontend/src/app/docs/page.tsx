"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { SiteHeader } from "@/components/site-header";
import { getMe } from "@/lib/api-client";
import type { User } from "@/lib/types";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

function CodeBlock({ children, label }: { children: string; label?: string }) {
  return (
    <div className="overflow-hidden rounded-lg border border-zinc-800 bg-zinc-950">
      {label && (
        <div className="border-b border-zinc-800 px-4 py-1.5 text-xs font-medium text-zinc-400">
          {label}
        </div>
      )}
      <pre className="overflow-x-auto p-4 font-mono text-xs leading-relaxed text-zinc-200">
        {children}
      </pre>
    </div>
  );
}

function Step({
  number,
  title,
  children,
}: {
  number: number;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section className="space-y-3">
      <h3 className="flex items-center gap-3 text-lg font-semibold text-zinc-950 dark:text-zinc-50">
        <span className="flex h-7 w-7 items-center justify-center rounded-full bg-zinc-900 text-xs font-bold text-white dark:bg-zinc-100 dark:text-zinc-950">
          {number}
        </span>
        {title}
      </h3>
      <div className="space-y-3 pl-10 text-sm text-zinc-700 dark:text-zinc-300">
        {children}
      </div>
    </section>
  );
}

const PYTHON_EXAMPLE = `"""Minimal ContextVault integration (Python 3.10+).

API keys are SERVER-SIDE credentials. Never ship them to browser or
mobile client code — call ContextVault from your backend only.
"""
import os
import uuid

import httpx

BASE_URL = os.environ["CONTEXTVAULT_BASE_URL"]      # e.g. https://api.example.com
API_KEY = os.environ["CONTEXTVAULT_API_KEY"]        # cv_live_... issued once

client = httpx.Client(
    base_url=BASE_URL,
    headers={"Authorization": f"Bearer {API_KEY}"},
    timeout=30.0,
)

# 1. Create a memory (namespace_id comes from your app setup).
namespace_id = os.environ["CONTEXTVAULT_NAMESPACE_ID"]
memory = client.post(
    "/v1/memories",
    headers={"Idempotency-Key": str(uuid.uuid4())},
    json={
        "namespace_id": namespace_id,
        "subject_id": "user_123",
        "content": "User prefers concise email summaries.",
        "tags": ["preference"],
        "metadata": {"source": "onboarding"},
    },
).json()
print("created:", memory["id"])

# 2. Hybrid search (pgvector + full-text, fused with RRF).
results = client.post(
    "/v1/memories/search",
    json={"query": "email preferences", "limit": 5},
).json()
for item in results["items"]:
    print(item["memory_id"], item["relevance_score"], item["content"][:80])

# 3. Update (optimistic locking via expected_version).
client.patch(
    f"/v1/memories/{memory['id']}",
    json={"content": "User prefers bullet-point email summaries.",
          "expected_version": memory["version"]},
)

# 4. Delete.
client.delete(f"/v1/memories/{memory['id']}")`;

const TS_EXAMPLE = `/**
 * Minimal ContextVault integration (TypeScript / Node 18+).
 *
 * API keys are SERVER-SIDE credentials. Never expose them in
 * browser or client-side code — call ContextVault from your backend.
 */

const BASE_URL = process.env.CONTEXTVAULT_BASE_URL!;
const API_KEY = process.env.CONTEXTVAULT_API_KEY!; // cv_live_... shown once

async function cvFetch(path: string, init?: RequestInit) {
  const res = await fetch(\`\${BASE_URL}\${path}\`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      Authorization: \`Bearer \${API_KEY}\`,
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(\`ContextVault \${res.status}: \${body?.detail ?? res.statusText}\`);
  }
  return res.status === 204 ? null : res.json();
}

// Create a memory.
const memory = await cvFetch("/v1/memories", {
  method: "POST",
  headers: { "Idempotency-Key": crypto.randomUUID() },
  body: JSON.stringify({
    namespace_id: process.env.CONTEXTVAULT_NAMESPACE_ID,
    subject_id: "user_123",
    content: "User prefers concise email summaries.",
    tags: ["preference"],
  }),
});

// Hybrid search.
const results = await cvFetch("/v1/memories/search", {
  method: "POST",
  body: JSON.stringify({ query: "email preferences", limit: 5 }),
});

// Update + delete.
await cvFetch(\`/v1/memories/\${memory.id}\`, {
  method: "PATCH",
  body: JSON.stringify({ content: "Updated summary preference." }),
});
await cvFetch(\`/v1/memories/\${memory.id}\`, { method: "DELETE" });`;

export default function DocsPage() {
  const [user, setUser] = useState<User | null>(null);
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    getMe(controller.signal)
      .then((session) => setUser(session.user))
      .catch(() => {})
      .finally(() => setChecked(true));
    return () => controller.abort();
  }, []);

  return (
    <div className="min-h-screen bg-zinc-50 dark:bg-black">
      {checked && user ? (
        <SiteHeader user={user} />
      ) : (
        <header className="border-b border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-950">
          <div className="mx-auto flex w-full max-w-4xl items-center justify-between px-6 py-4">
            <Link
              href="/"
              className="text-sm font-semibold tracking-tight text-zinc-950 dark:text-zinc-50"
            >
              ContextVault
            </Link>
            <nav className="flex gap-3 text-sm">
              <Link href="/login" className="font-medium text-zinc-600 hover:underline dark:text-zinc-400">
                Sign in
              </Link>
              <Link href="/register" className="font-medium text-zinc-900 hover:underline dark:text-zinc-100">
                Register
              </Link>
            </nav>
          </div>
        </header>
      )}

      <main className="mx-auto w-full max-w-4xl space-y-10 px-6 py-12">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
            Integration Guide
          </h1>
          <p className="mt-2 text-base text-zinc-600 dark:text-zinc-400">
            End-to-end walkthrough: create an application, namespace, agent, permissions,
            and an API key — then store and search memories from your backend.
          </p>
        </div>

        <div className="rounded-xl border border-amber-300 bg-amber-50 p-5 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100">
          <p className="font-semibold">API keys are server-side credentials.</p>
          <p className="mt-1">
            A ContextVault API key (<code className="font-mono">cv_live_...</code>) grants full
            machine access to your agent&apos;s permitted namespaces. It is shown{" "}
            <strong>only once</strong> at creation and cannot be recovered. Store it in a
            secrets manager and call ContextVault exclusively from your backend — never embed
            it in browser, mobile, or client-side code.
          </p>
        </div>

        <div className="space-y-10">
          <Step number={1} title="Create an application">
            <p>
              Sign in to the dashboard and create an application (or use the API). Each
              application is an isolated tenant boundary for namespaces, agents, and memories.
            </p>
            <CodeBlock label="POST /v1/apps" >{`curl -X POST ${API_BASE}/v1/apps \\
  -H "Content-Type: application/json" \\
  -H "X-CSRF-Token: $CSRF_TOKEN" \\
  -b cookies.txt \\
  -d '{"name": "Support Copilot", "slug": "support-copilot"}'

# 201 Created
{
  "id": "9f1c...",
  "user_id": "...",
  "name": "Support Copilot",
  "slug": "support-copilot",
  "created_at": "2026-12-05T00:00:00Z",
  "updated_at": "2026-12-05T00:00:00Z"
}`}</CodeBlock>
          </Step>

          <Step number={2} title="Create a namespace">
            <p>
              Namespaces are logical memory partitions inside an application. Create one per
              domain (e.g. <code className="font-mono">support-knowledge</code>,{" "}
              <code className="font-mono">user-preferences</code>).
            </p>
            <CodeBlock label="POST /v1/apps/{application_id}/namespaces">{`curl -X POST ${API_BASE}/v1/apps/9f1c.../namespaces \\
  -H "Content-Type: application/json" \\
  -H "X-CSRF-Token: $CSRF_TOKEN" \\
  -b cookies.txt \\
  -d '{"name": "Support Knowledge", "slug": "support-knowledge"}'

# 201 Created
{
  "id": "4a2b...",
  "application_id": "9f1c...",
  "name": "Support Knowledge",
  "slug": "support-knowledge",
  "description": null,
  "created_at": "2026-12-05T00:00:00Z",
  "updated_at": "2026-12-05T00:00:00Z"
}`}</CodeBlock>
          </Step>

          <Step number={3} title="Create an agent">
            <p>
              Agents are machine identities that authenticate with API keys. Create one per
              workload (e.g. a support bot worker).
            </p>
            <CodeBlock label="POST /v1/apps/{application_id}/agents">{`curl -X POST ${API_BASE}/v1/apps/9f1c.../agents \\
  -H "Content-Type: application/json" \\
  -H "X-CSRF-Token: $CSRF_TOKEN" \\
  -b cookies.txt \\
  -d '{"name": "support-worker", "description": "Handles support chat memory"}'

# 201 Created
{
  "id": "7d3e...",
  "application_id": "9f1c...",
  "name": "support-worker",
  "description": "Handles support chat memory",
  "is_active": true,
  "created_at": "2026-12-05T00:00:00Z",
  "updated_at": "2026-12-05T00:00:00Z"
}`}</CodeBlock>
          </Step>

          <Step number={4} title="Grant namespace permissions">
            <p>
              Permissions are explicit and least-privilege: an agent gets{" "}
              <code className="font-mono">can_read</code>,{" "}
              <code className="font-mono">can_write</code>, and{" "}
              <code className="font-mono">can_delete</code> per namespace. Nothing is granted
              automatically — unassigned namespaces are denied.
            </p>
            <CodeBlock label="PUT /v1/agents/{agent_id}/namespaces/{namespace_id}/permissions">{`curl -X PUT ${API_BASE}/v1/agents/7d3e.../namespaces/4a2b.../permissions \\
  -H "Content-Type: application/json" \\
  -H "X-CSRF-Token: $CSRF_TOKEN" \\
  -b cookies.txt \\
  -d '{"can_read": true, "can_write": true, "can_delete": false}'

# 200 OK — permission record with namespace_name / namespace_slug`}</CodeBlock>
          </Step>

          <Step number={5} title="Issue an API key">
            <p>
              Issue a key for the agent. The raw key is returned exactly once — copy it into
              your secrets manager immediately. Only a prefix and an HMAC-SHA256 hash are
              stored server-side.
            </p>
            <CodeBlock label="POST /v1/agents/{agent_id}/keys">{`curl -X POST ${API_BASE}/v1/agents/7d3e.../keys \\
  -H "Content-Type: application/json" \\
  -H "X-CSRF-Token: $CSRF_TOKEN" \\
  -b cookies.txt \\
  -d '{"name": "production", "expires_at": "2027-01-01T00:00:00Z"}'

# 201 Created — api_key shown ONCE
{
  "id": "...",
  "key_prefix": "cv_live_a1b2",
  "api_key": "cv_live_a1b2_9f8e7d6c5b4a...",
  "last_used_at": null,
  "expires_at": "2027-01-01T00:00:00Z",
  "revoked_at": null,
  "created_at": "2026-12-05T00:00:00Z"
}`}</CodeBlock>
            <p>
              Revoke a key any time with{" "}
              <code className="font-mono">DELETE /v1/keys/{"{key_id}"}</code>. Revoked and
              expired keys fail authentication immediately.
            </p>
          </Step>

          <Step number={6} title="Configure an HTTP client">
            <p>
              All data-plane endpoints authenticate with{" "}
              <code className="font-mono">Authorization: Bearer cv_live_...</code>. No cookies
              or CSRF are involved — this is a machine API.
            </p>
            <CodeBlock label="Request headers">{`Authorization: Bearer cv_live_a1b2_9f8e7d6c5b4a...
Content-Type: application/json
# Optional: Idempotency-Key on POST /v1/memories for safe retries`}</CodeBlock>
            <p>
              Machine endpoints live under <code className="font-mono">/v1</code>:{" "}
              <code className="font-mono">GET /v1/agents/me</code> introspects the agent and
              its permissions; memory endpoints are listed below.
            </p>
          </Step>

          <Step number={7} title="Create a memory">
            <CodeBlock label="POST /v1/memories → 201 Created">{`curl -X POST ${API_BASE}/v1/memories \\
  -H "Authorization: Bearer $API_KEY" \\
  -H "Content-Type: application/json" \\
  -H "Idempotency-Key: $(uuidgen)" \\
  -d '{
    "namespace_id": "4a2b...",
    "subject_id": "user_123",
    "content": "User prefers concise email summaries.",
    "metadata": {"source": "onboarding"},
    "tags": ["preference"],
    "importance_score": 0.7,
    "expires_at": "2027-06-01T00:00:00Z"
  }'

{
  "id": "c0ffee...",
  "application_id": "9f1c...",
  "namespace_id": "4a2b...",
  "created_by_agent_id": "7d3e...",
  "subject_id": "user_123",
  "content": "User prefers concise email summaries.",
  "metadata": {"source": "onboarding"},
  "tags": ["preference"],
  "importance_score": 0.7,
  "version": 1,
  "expires_at": "2027-06-01T00:00:00Z",
  "created_at": "2026-12-05T00:00:00Z",
  "updated_at": "2026-12-05T00:00:00Z"
}`}</CodeBlock>
            <p>
              Embeddings are generated synchronously — the response only returns after the
              vector is stored. <code className="font-mono">Idempotency-Key</code> makes
              retries safe: same key + same payload replays the original response
              (<code className="font-mono">X-Idempotency-Replayed: true</code>); same key +
              different payload returns <code className="font-mono">409</code>.
            </p>
          </Step>

          <Step number={8} title="Search memories">
            <p>
              <code className="font-mono">POST /v1/memories/search</code> runs hybrid
              retrieval — pgvector cosine similarity + PostgreSQL full-text search — fused
              with Reciprocal Rank Fusion. Only namespaces with explicit{" "}
              <code className="font-mono">can_read</code> permission are searched.
            </p>
            <CodeBlock label="POST /v1/memories/search → 200 OK">{`curl -X POST ${API_BASE}/v1/memories/search \\
  -H "Authorization: Bearer $API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{
    "query": "email preferences",
    "namespace_id": "4a2b...",
    "subject_id": "user_123",
    "tags": ["preference"],
    "limit": 10,
    "offset": 0
  }'

{
  "query": "email preferences",
  "items": [
    {
      "memory_id": "c0ffee...",
      "namespace_id": "4a2b...",
      "subject_id": "user_123",
      "content": "User prefers concise email summaries.",
      "metadata": {},
      "tags": ["preference"],
      "importance_score": 0.7,
      "created_at": "2026-12-05T00:00:00Z",
      "updated_at": "2026-12-05T00:00:00Z",
      "expires_at": "2027-06-01T00:00:00Z",
      "relevance_score": 0.0328
    }
  ],
  "total": 1,
  "limit": 10,
  "offset": 0,
  "has_more": false
}`}</CodeBlock>
            <p>
              Filters: <code className="font-mono">namespace_id</code>,{" "}
              <code className="font-mono">subject_id</code>, <code className="font-mono">tags</code>,{" "}
              <code className="font-mono">created_after</code>,{" "}
              <code className="font-mono">created_before</code>,{" "}
              <code className="font-mono">expires_before</code>. Omit{" "}
              <code className="font-mono">namespace_id</code> to search every readable
              namespace.
            </p>
          </Step>

          <Step number={9} title="Update and delete memories">
            <CodeBlock label="PATCH /v1/memories/{memory_id}">{`curl -X PATCH ${API_BASE}/v1/memories/c0ffee... \\
  -H "Authorization: Bearer $API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{
    "content": "User prefers bullet-point email summaries.",
    "expected_version": 1
  }'

# 200 OK — version increments to 2; the embedding is regenerated
# only when content changes.

curl -X DELETE ${API_BASE}/v1/memories/c0ffee... \\
  -H "Authorization: Bearer $API_KEY"

# 204 No Content — hard delete; embeddings cascade.`}</CodeBlock>
            <p>
              <code className="font-mono">expected_version</code> enables optimistic
              locking — a stale version returns <code className="font-mono">409</code>. Use{" "}
              <code className="font-mono">GET /v1/memories</code> to list memories with
              filters (<code className="font-mono">namespace_id</code>,{" "}
              <code className="font-mono">subject_id</code>, <code className="font-mono">tags</code>,{" "}
              <code className="font-mono">created_after/before</code>,{" "}
              <code className="font-mono">expires_before</code>, <code className="font-mono">limit</code>,{" "}
              <code className="font-mono">offset</code>).
            </p>
          </Step>

          <Step number={10} title="Handle errors and rate limits">
            <CodeBlock label="Error & rate-limit reference">{`401 Unauthorized
  Invalid, expired, or revoked API key — or inactive agent.
  {"detail": "Invalid API key"}  +  WWW-Authenticate: Bearer

403 Forbidden
  Valid key but insufficient namespace permission
  (missing can_read / can_write / can_delete).

404 Not Found
  Memory, namespace, or agent does not exist inside your
  application — cross-tenant ids look identical to missing ones.

409 Conflict
  Idempotency-Key reused with a different payload, an
  in-flight duplicate request, or an expected_version mismatch.

422 Unprocessable Content
  Validation failure (blank content, bad slug, naive datetime,
  oversized payload, etc.).

429 Too Many Requests
  Per-agent fixed-window rate limit exceeded.
  Retry-After: <seconds>
  X-RateLimit-Limit / X-RateLimit-Remaining / X-RateLimit-Reset

503 Service Unavailable
  Embedding provider unavailable or search storage error — retry
  with backoff.`}</CodeBlock>
            <p>
              Rate limits are fixed 60-second windows per agent (default 60
              req/min, configurable). Honor <code className="font-mono">Retry-After</code>{" "}
              and exponential backoff for 5xx responses. Monitor your usage on the{" "}
              <Link href="/activity" className="font-medium underline">
                Activity
              </Link>{" "}
              page.
            </p>
          </Step>
        </div>

        <section className="space-y-4 rounded-xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <h2 className="text-lg font-semibold text-zinc-950 dark:text-zinc-50">
            Minimal integrations
          </h2>
          <p className="text-sm text-zinc-600 dark:text-zinc-400">
            Both examples read credentials from environment variables — never hard-code keys.
          </p>
          <CodeBlock label="Python (httpx)">{PYTHON_EXAMPLE}</CodeBlock>
          <CodeBlock label="TypeScript (Node fetch)">{TS_EXAMPLE}</CodeBlock>
        </section>

        <p className="text-xs text-zinc-500 dark:text-zinc-400">
          Machine auth details, session/CSRF model, and endpoint reference:{" "}
          <code className="font-mono">docs/api.md</code> in the repository.
        </p>
      </main>
    </div>
  );
}
