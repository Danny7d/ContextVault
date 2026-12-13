#!/usr/bin/env python3
"""Retrieval quality eval for ContextVault hybrid search.

Seeds a fixed set of memories into a namespace, issues paraphrased queries,
and reports recall@1 / recall@5 so embedding, FTS, and RRF tuning changes are
measurable. Runs against any deployment with a developer API key.

Usage (from backend/, venv active):

    python scripts/eval_retrieval.py --api-key cv_live_... --namespace shared-memory
    python scripts/eval_retrieval.py --api-key cv_live_... --namespace shared-memory --cleanup

Env fallbacks: CONTEXTVAULT_URL, CONTEXTVAULT_API_KEY.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEFAULT_URL = "https://contextvault-ahlx.onrender.com"
EVAL_TAG = "retrieval-eval"

# (memory content, list of queries that should retrieve it)
CORPUS: list[tuple[str, list[str]]] = [
    (
        "The deploy pipeline runs on Render with migrations applied at build time; "
        "a failed alembic upgrade blocks the deploy.",
        ["how does deployment work", "what runs migrations", "render deploy steps"],
    ),
    (
        "API keys are stored as HMAC-SHA256 digests keyed by API_KEY_PEPPER and are "
        "shown to the user exactly once at creation.",
        ["how are api keys stored", "where is the raw key shown", "key hashing pepper"],
    ),
    (
        "Subject tokens are short-lived HS256 JWTs bound to the issuing API key, "
        "namespace allowlist, and operations; production requires them on memory routes.",
        ["what is a subject token", "jwt claims for customer scoping", "token lifetime"],
    ),
    (
        "Hybrid search combines pgvector cosine distance and Postgres full-text "
        "search with reciprocal rank fusion at k=60.",
        ["how does search ranking work", "what is rrf", "vector vs lexical search"],
    ),
    (
        "Memories are deduplicated at write time when cosine similarity to an "
        "existing memory in the same subject scope exceeds 0.95.",
        ["duplicate memory prevention", "dedupe threshold", "similarity cutoff"],
    ),
    (
        "Projects get a dedicated namespace at creation so permissions, memories, "
        "and events share one authorization boundary.",
        ["project namespace layout", "how are projects authorized", "project memory isolation"],
    ),
    (
        "The cv CLI mints a fresh subject token per invocation and stores session "
        "summaries under subject cv-cli with include_shared reads.",
        ["how does the cli authenticate", "cv token handling", "cli subject id"],
    ),
    (
        "Session hooks resolve the project from the git origin remote URL stored "
        "as the project external_ref.",
        ["how are projects matched to repos", "external_ref git remote", "project detection"],
    ),
    (
        "Rate limits use a fixed window per agent with X-RateLimit headers and "
        "429 responses carrying Retry-After.",
        ["rate limit behavior", "too many requests response", "per agent throttling"],
    ),
    (
        "Archival is reserved via memories.archived_at; all reads currently filter "
        "archived rows out by default.",
        ["memory archival status", "archived_at column", "soft delete plan"],
    ),
]


def request(
    base: str,
    method: str,
    path: str,
    api_key: str,
    body: dict | None = None,
    subject_token: str | None = None,
) -> dict | list:
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if subject_token:
        headers["X-Subject-Token"] = subject_token
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise SystemExit(f"HTTP {exc.code} {method} {path}: {detail}") from exc


def mint_token(base: str, api_key: str, namespace_ids: list[str], operations: list[str]) -> str:
    payload = request(
        base,
        "POST",
        "/v1/subject-tokens",
        api_key,
        {
            "subject_id": f"eval-{uuid.uuid4().hex[:8]}",
            "namespace_ids": namespace_ids,
            "operations": operations,
            "include_shared": True,
            "ttl_seconds": 3600,
        },
    )
    return payload["subject_token"]


def resolve_namespace(base: str, api_key: str, ref: str) -> dict:
    needle = ref.strip().lower()
    payload = request(base, "GET", "/v1/namespaces", api_key)
    for ns in payload.get("items", []):
        if needle in {ns["id"].lower(), ns.get("slug", "").lower(), ns["name"].lower()}:
            return ns
    raise SystemExit(f"namespace not found or not permitted: {ref}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("CONTEXTVAULT_URL", DEFAULT_URL))
    parser.add_argument("--api-key", default=os.environ.get("CONTEXTVAULT_API_KEY"))
    parser.add_argument("--namespace", required=True, help="namespace UUID, slug, or name")
    parser.add_argument("--k", type=int, default=5, help="recall cutoff (default 5)")
    parser.add_argument("--cleanup", action="store_true", help="delete eval memories afterwards")
    args = parser.parse_args()

    if not args.api_key:
        raise SystemExit("missing --api-key / CONTEXTVAULT_API_KEY")
    base = args.url.rstrip("/")

    ns = resolve_namespace(base, args.api_key, args.namespace)
    token = mint_token(base, args.api_key, [ns["id"]], ["read", "write", "delete"])

    created_ids: list[str] = []
    try:
        # Seed corpus — write with a shared subject via include_shared reads;
        # subject-scoped writes keep eval data out of other subjects' views.
        for idx, (content, _queries) in enumerate(CORPUS):
            resp = request(
                base,
                "POST",
                "/v1/memories",
                args.api_key,
                {
                    "namespace_id": ns["id"],
                    "content": content,
                    "tags": [EVAL_TAG, f"eval-{idx:02d}"],
                    "importance_score": 0.7,
                },
                subject_token=token,
            )
            if resp.get("deduplicated"):
                print(f"note: corpus[{idx}] deduplicated onto existing memory", file=sys.stderr)
            created_ids.append(resp["id"])

        hits_at = {1: 0, args.k: 0}
        total_queries = 0
        misses: list[str] = []
        for idx, (_content, queries) in enumerate(CORPUS):
            expected = created_ids[idx]
            for query in queries:
                total_queries += 1
                result = request(
                    base,
                    "POST",
                    "/v1/memories/search",
                    args.api_key,
                    {
                        "query": query,
                        "namespace_id": ns["id"],
                        "limit": max(args.k, 10),
                    },
                    subject_token=token,
                )
                ranked = [item["memory_id"] for item in result.get("items", [])]
                rank = ranked.index(expected) + 1 if expected in ranked else None
                for k in hits_at:
                    if rank is not None and rank <= k:
                        hits_at[k] += 1
                if rank is None or rank > args.k:
                    misses.append(f"  MISS corpus[{idx}] q={query!r} rank={rank}")

        print(f"namespace: {ns.get('slug') or ns['name']} ({ns['id']})")
        print(f"queries:   {total_queries} across {len(CORPUS)} memories")
        print(f"recall@1:  {hits_at[1] / total_queries:.3f}")
        print(f"recall@{args.k}:  {hits_at[args.k] / total_queries:.3f}")
        if misses:
            print("misses:")
            print("\n".join(misses))
        return 0
    finally:
        if args.cleanup:
            for memory_id in created_ids:
                req = urllib.request.Request(
                    f"{base}/v1/memories/{memory_id}",
                    method="DELETE",
                    headers={
                        "Authorization": f"Bearer {args.api_key}",
                        "X-Subject-Token": token,
                    },
                )
                try:
                    urllib.request.urlopen(req, timeout=30).read()
                except urllib.error.HTTPError as exc:
                    print(f"cleanup: delete {memory_id} -> HTTP {exc.code}", file=sys.stderr)
            print(f"cleaned up {len(created_ids)} eval memories")


if __name__ == "__main__":
    sys.exit(main())
