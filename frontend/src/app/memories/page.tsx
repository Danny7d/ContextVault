"use client";

import Link from "next/link";
import { Database } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";

import { SiteHeader } from "@/components/site-header";
import {
  ApiClientError,
  browseControlMemories,
  getMe,
  listApplications,
  listNamespaces,
  searchControlMemories,
} from "@/lib/api-client";
import type {
  Application,
  ControlMemory,
  MemoryBrowseStatus,
  MemorySearchResponse,
  MemorySearchResultItem,
  Namespace,
  User,
} from "@/lib/types";

const PAGE_SIZE = 20;

interface MemoryFilters {
  applicationId: string;
  namespaceId: string;
  subjectId: string;
  tags: string;
  status: MemoryBrowseStatus;
  createdAfter: string;
  createdBefore: string;
}

const EMPTY_FILTERS: MemoryFilters = {
  applicationId: "",
  namespaceId: "",
  subjectId: "",
  tags: "",
  status: "all",
  createdAfter: "",
  createdBefore: "",
};

function toIsoDateTime(localValue: string): string | undefined {
  if (!localValue) {
    return undefined;
  }
  const parsed = new Date(localValue);
  return Number.isNaN(parsed.getTime()) ? undefined : parsed.toISOString();
}

function statusBadge(memory: { is_expired: boolean; is_archived: boolean }) {
  if (memory.is_archived) {
    return { label: "Archived", className: "bg-zinc-200 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300" };
  }
  if (memory.is_expired) {
    return { label: "Expired", className: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300" };
  }
  return { label: "Active", className: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300" };
}

export default function MemoriesPage() {
  const [user, setUser] = useState<User | null>(null);
  const [applications, setApplications] = useState<Application[]>([]);
  const [namespacesByApp, setNamespacesByApp] = useState<Record<string, Namespace[]>>({});
  const [isLoadingMeta, setIsLoadingMeta] = useState(true);

  const [filters, setFilters] = useState<MemoryFilters>(EMPTY_FILTERS);
  const [appliedFilters, setAppliedFilters] = useState<MemoryFilters>(EMPTY_FILTERS);

  const [memories, setMemories] = useState<ControlMemory[]>([]);
  const [searchResults, setSearchResults] = useState<MemorySearchResponse | null>(null);
  const [mode, setMode] = useState<"browse" | "search">("browse");
  const [searchQuery, setSearchQuery] = useState("");
  const [appliedSearchQuery, setAppliedSearchQuery] = useState("");

  const [total, setTotal] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [page, setPage] = useState(0);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([getMe(controller.signal), listApplications(controller.signal)])
      .then(async ([session, apps]) => {
        setUser(session.user);
        setApplications(apps.items);
        const nsEntries = await Promise.all(
          apps.items.map(async (app) => {
            try {
              const ns = await listNamespaces(app.id, controller.signal);
              return [app.id, ns.items] as const;
            } catch {
              return [app.id, [] as Namespace[]] as const;
            }
          }),
        );
        setNamespacesByApp(Object.fromEntries(nsEntries));
        setError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (err instanceof ApiClientError && err.status === 401) {
          setUnauthorized(true);
        } else {
          setError(err instanceof ApiClientError ? err.detail : "Failed to load memories page.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIsLoadingMeta(false);
        }
      });
    return () => controller.abort();
  }, []);

  const namespaceOptions = useMemo(() => {
    if (!appliedFilters.applicationId) {
      return Object.values(namespacesByApp).flat();
    }
    return namespacesByApp[appliedFilters.applicationId] ?? [];
  }, [namespacesByApp, appliedFilters.applicationId]);

  const loadBrowse = useCallback(
    async (signal?: AbortSignal) => {
      setIsLoading(true);
      setError(null);
      try {
        const result = await browseControlMemories(
          {
            application_id: appliedFilters.applicationId || undefined,
            namespace_id: appliedFilters.namespaceId || undefined,
            subject_id: appliedFilters.subjectId.trim() || undefined,
            tags: appliedFilters.tags.trim() || undefined,
            status: appliedFilters.status,
            created_after: toIsoDateTime(appliedFilters.createdAfter),
            created_before: toIsoDateTime(appliedFilters.createdBefore),
            limit: PAGE_SIZE,
            offset: page * PAGE_SIZE,
          },
          signal,
        );
        setMemories(result.items);
        setTotal(result.total);
        setHasMore(result.has_more);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setError(err instanceof ApiClientError ? err.detail : "Failed to load memories.");
      } finally {
        if (!signal?.aborted) {
          setIsLoading(false);
        }
      }
    },
    [appliedFilters, page],
  );

  const runSearch = useCallback(
    async (signal?: AbortSignal) => {
      if (!appliedSearchQuery.trim()) {
        return;
      }
      setIsLoading(true);
      setError(null);
      try {
        const tags = appliedFilters.tags
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean);
        const result = await searchControlMemories(
          {
            query: appliedSearchQuery.trim(),
            application_id: appliedFilters.applicationId || null,
            namespace_id: appliedFilters.namespaceId || null,
            subject_id: appliedFilters.subjectId.trim() || null,
            tags: tags.length ? tags : null,
            created_after: toIsoDateTime(appliedFilters.createdAfter) ?? null,
            created_before: toIsoDateTime(appliedFilters.createdBefore) ?? null,
            limit: PAGE_SIZE,
            offset: page * PAGE_SIZE,
          },
          signal,
        );
        setSearchResults(result);
        setTotal(result.total);
        setHasMore(result.has_more);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setError(err instanceof ApiClientError ? err.detail : "Search failed.");
      } finally {
        if (!signal?.aborted) {
          setIsLoading(false);
        }
      }
    },
    [appliedFilters, appliedSearchQuery, page],
  );

  useEffect(() => {
    if (!user || isLoadingMeta) {
      return;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => {
      if (mode === "browse") {
        void loadBrowse(controller.signal);
      } else {
        void runSearch(controller.signal);
      }
    }, 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [user, isLoadingMeta, mode, loadBrowse, runSearch]);

  function handleApplyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAppliedFilters(filters);
    setPage(0);
    setSearchResults(null);
    if (mode === "search") {
      setAppliedSearchQuery(searchQuery);
    }
  }

  function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMode("search");
    setAppliedFilters(filters);
    setAppliedSearchQuery(searchQuery);
    setPage(0);
    setSearchResults(null);
  }

  function handleBrowseMode() {
    setMode("browse");
    setAppliedFilters(filters);
    setPage(0);
    setSearchResults(null);
  }

  if (isLoadingMeta) {
    return (
      <div className="min-h-screen bg-zinc-50 dark:bg-black">
        <main className="mx-auto w-full max-w-6xl px-6 py-12">
          <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading memory explorer...</p>
        </main>
      </div>
    );
  }

  if (unauthorized || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-zinc-50 px-6 dark:bg-black">
        <div className="w-full max-w-md rounded-2xl border border-zinc-200 bg-white p-8 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <h1 className="text-2xl font-semibold text-zinc-950 dark:text-zinc-50">
            Authentication required
          </h1>
          <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
            Sign in to browse stored memories.
          </p>
          <Link
            href="/login"
            className="mt-6 inline-block rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
          >
            Sign in
          </Link>
        </div>
      </div>
    );
  }

  const namespaceNameById = new Map(
    Object.values(namespacesByApp)
      .flat()
      .map((ns) => [ns.id, ns.name] as const),
  );

  return (
    <div className="min-h-screen bg-zinc-50 dark:bg-black">
      <SiteHeader user={user} />
      <main className="mx-auto w-full max-w-6xl space-y-6 px-6 py-10">
        <div className="flex items-center gap-3">
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-indigo-100 text-indigo-600 dark:bg-indigo-950 dark:text-indigo-300">
            <Database className="h-5.5 w-5.5" />
          </span>
          <div>
            <h1 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
              Memory Explorer
            </h1>
            <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
              Browse and search memories across your applications. Agents still require
              explicit namespace permissions for data-plane access.
            </p>
          </div>
        </div>

        {error && (
          <p
            role="alert"
            className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300"
          >
            {error}
          </p>
        )}

        <section className="rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <form
            onSubmit={handleApplyFilters}
            className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4"
            aria-label="Memory filters"
          >
            <div>
              <label htmlFor="mem-app" className="block text-sm font-medium">
                Application
              </label>
              <select
                id="mem-app"
                value={filters.applicationId}
                onChange={(e) =>
                  setFilters((f) => ({ ...f, applicationId: e.target.value, namespaceId: "" }))
                }
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              >
                <option value="">All applications</option>
                {applications.map((app) => (
                  <option key={app.id} value={app.id}>
                    {app.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="mem-ns" className="block text-sm font-medium">
                Namespace
              </label>
              <select
                id="mem-ns"
                value={filters.namespaceId}
                onChange={(e) => setFilters((f) => ({ ...f, namespaceId: e.target.value }))}
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              >
                <option value="">All namespaces</option>
                {namespaceOptions.map((ns) => (
                  <option key={ns.id} value={ns.id}>
                    {ns.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="mem-subject" className="block text-sm font-medium">
                Subject ID
              </label>
              <input
                id="mem-subject"
                type="text"
                value={filters.subjectId}
                onChange={(e) => setFilters((f) => ({ ...f, subjectId: e.target.value }))}
                placeholder="cust_123"
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              />
            </div>
            <div>
              <label htmlFor="mem-tags" className="block text-sm font-medium">
                Tags
              </label>
              <input
                id="mem-tags"
                type="text"
                value={filters.tags}
                onChange={(e) => setFilters((f) => ({ ...f, tags: e.target.value }))}
                placeholder="billing, vip"
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              />
            </div>
            <div>
              <label htmlFor="mem-status" className="block text-sm font-medium">
                Status
              </label>
              <select
                id="mem-status"
                value={filters.status}
                onChange={(e) =>
                  setFilters((f) => ({ ...f, status: e.target.value as MemoryBrowseStatus }))
                }
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              >
                <option value="all">All</option>
                <option value="active">Active</option>
                <option value="expired">Expired</option>
                <option value="archived">Archived</option>
              </select>
            </div>
            <div>
              <label htmlFor="mem-after" className="block text-sm font-medium">
                Created after
              </label>
              <input
                id="mem-after"
                type="datetime-local"
                value={filters.createdAfter}
                onChange={(e) => setFilters((f) => ({ ...f, createdAfter: e.target.value }))}
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              />
            </div>
            <div>
              <label htmlFor="mem-before" className="block text-sm font-medium">
                Created before
              </label>
              <input
                id="mem-before"
                type="datetime-local"
                value={filters.createdBefore}
                onChange={(e) => setFilters((f) => ({ ...f, createdBefore: e.target.value }))}
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              />
            </div>
            <div className="flex items-end gap-2">
              <button
                type="submit"
                className="rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
              >
                Apply filters
              </button>
              {mode === "search" && (
                <button
                  type="button"
                  onClick={handleBrowseMode}
                  className="rounded-lg border border-zinc-300 px-4 py-2 text-sm font-medium hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-900"
                >
                  Browse mode
                </button>
              )}
            </div>
          </form>

          <form onSubmit={handleSearchSubmit} className="mt-4 flex gap-2">
            <label htmlFor="mem-search" className="sr-only">
              Hybrid search query
            </label>
            <input
              id="mem-search"
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Semantic + full-text search across your memories..."
              className="flex-1 rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
            <button
              type="submit"
              disabled={!searchQuery.trim()}
              className="rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              Search
            </button>
          </form>
        </section>

        <section className="rounded-2xl border border-zinc-200 bg-white shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-800">
            <h2 className="text-lg font-semibold text-zinc-950 dark:text-zinc-50">
              {mode === "search"
                ? `Search results (${total})`
                : `Memories (${total})`}
            </h2>
            {mode === "search" && appliedSearchQuery && (
              <p className="text-xs text-zinc-500 dark:text-zinc-400">
                Query: &quot;{appliedSearchQuery}&quot; — hybrid vector + full-text ranking
              </p>
            )}
          </div>

          {isLoading ? (
            <p className="px-6 py-8 text-sm text-zinc-500 dark:text-zinc-400">Loading...</p>
          ) : mode === "search" ? (
            searchResults === null || searchResults.items.length === 0 ? (
              <p className="px-6 py-8 text-sm text-zinc-500 dark:text-zinc-400">
                {appliedSearchQuery
                  ? "No memories matched your search."
                  : "Enter a search query above."}
              </p>
            ) : (
              <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
                {searchResults.items.map((item) => (
                  <SearchResultRow
                    key={item.memory_id}
                    item={item}
                    namespaceName={namespaceNameById.get(item.namespace_id) ?? "Unknown"}
                  />
                ))}
              </ul>
            )
          ) : memories.length === 0 ? (
            <div className="px-6 py-10 text-center">
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                No memories found for the current filters.
              </p>
              <p className="mt-1 text-xs text-zinc-400 dark:text-zinc-500">
                Memories are created by agents via the data-plane API.
              </p>
            </div>
          ) : (
            <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
              {memories.map((memory) => (
                <MemoryRow
                  key={memory.id}
                  memory={memory}
                  expanded={expandedId === memory.id}
                  onToggle={() =>
                    setExpandedId((prev) => (prev === memory.id ? null : memory.id))
                  }
                />
              ))}
            </ul>
          )}

          {(mode === "browse" ? memories.length > 0 : (searchResults?.items.length ?? 0) > 0) && (
            <div className="flex items-center justify-between border-t border-zinc-200 px-6 py-4 dark:border-zinc-800">
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                Page {page + 1} · showing{" "}
                {mode === "search"
                  ? (searchResults?.items.length ?? 0)
                  : memories.length}{" "}
                of {total}
              </p>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={page === 0 || isLoading}
                  onClick={() => setPage((p) => Math.max(0, p - 1))}
                  className="rounded-lg border border-zinc-300 px-3 py-1.5 text-sm font-medium disabled:opacity-50 dark:border-zinc-700"
                >
                  Previous
                </button>
                <button
                  type="button"
                  disabled={!hasMore || isLoading}
                  onClick={() => setPage((p) => p + 1)}
                  className="rounded-lg border border-zinc-300 px-3 py-1.5 text-sm font-medium disabled:opacity-50 dark:border-zinc-700"
                >
                  Next
                </button>
              </div>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}

function MemoryRow({
  memory,
  expanded,
  onToggle,
}: {
  memory: ControlMemory;
  expanded: boolean;
  onToggle: () => void;
}) {
  const badge = statusBadge(memory);
  return (
    <li>
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="flex w-full flex-wrap items-start justify-between gap-3 px-6 py-4 text-left transition hover:bg-zinc-50 dark:hover:bg-zinc-900/50"
      >
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${badge.className}`}>
              {badge.label}
            </span>
            <span className="text-xs text-zinc-500 dark:text-zinc-400">
              {memory.application_name} / {memory.namespace_name}
            </span>
            {memory.subject_id && (
              <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-xs text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
                {memory.subject_id}
              </span>
            )}
          </div>
          <p className="mt-2 line-clamp-2 text-sm text-zinc-800 dark:text-zinc-200">
            {memory.content}
          </p>
          {memory.tags.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1">
              {memory.tags.map((tag) => (
                <span
                  key={tag}
                  className="rounded-full border border-zinc-200 px-2 py-0.5 text-xs text-zinc-500 dark:border-zinc-700 dark:text-zinc-400"
                >
                  {tag}
                </span>
              ))}
            </div>
          )}
        </div>
        <div className="text-right text-xs text-zinc-500 dark:text-zinc-400">
          <p>{new Date(memory.created_at).toLocaleString()}</p>
          <p className="mt-0.5">v{memory.version}</p>
        </div>
      </button>
      {expanded && (
        <div className="border-t border-zinc-200 bg-zinc-50 px-6 py-4 text-sm dark:border-zinc-800 dark:bg-zinc-900/40">
          <p className="whitespace-pre-wrap text-zinc-800 dark:text-zinc-200">
            {memory.content}
          </p>
          <dl className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-zinc-500">Created</dt>
              <dd className="mt-0.5 text-zinc-800 dark:text-zinc-200">
                {new Date(memory.created_at).toLocaleString()}
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-zinc-500">Updated</dt>
              <dd className="mt-0.5 text-zinc-800 dark:text-zinc-200">
                {new Date(memory.updated_at).toLocaleString()}
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-zinc-500">Expires</dt>
              <dd className="mt-0.5 text-zinc-800 dark:text-zinc-200">
                {memory.expires_at
                  ? new Date(memory.expires_at).toLocaleString()
                  : "Never"}
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-zinc-500">Importance</dt>
              <dd className="mt-0.5 text-zinc-800 dark:text-zinc-200">
                {memory.importance_score.toFixed(2)}
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-zinc-500">Version</dt>
              <dd className="mt-0.5 text-zinc-800 dark:text-zinc-200">{memory.version}</dd>
            </div>
            <div>
              <dt className="text-xs font-medium uppercase tracking-wider text-zinc-500">Memory ID</dt>
              <dd className="mt-0.5 font-mono text-xs text-zinc-600 dark:text-zinc-300">
                {memory.id}
              </dd>
            </div>
          </dl>
          {Object.keys(memory.metadata).length > 0 && (
            <div className="mt-4">
              <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">Metadata</p>
              <pre className="mt-1 overflow-x-auto rounded-lg border border-zinc-200 bg-white p-3 font-mono text-xs text-zinc-700 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-300">
                {JSON.stringify(memory.metadata, null, 2)}
              </pre>
            </div>
          )}
        </div>
      )}
    </li>
  );
}

function SearchResultRow({
  item,
  namespaceName,
}: {
  item: MemorySearchResultItem;
  namespaceName: string;
}) {
  return (
    <li className="px-6 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded-full bg-sky-100 px-2 py-0.5 text-xs font-medium text-sky-800 dark:bg-sky-950 dark:text-sky-300">
          relevance {item.relevance_score.toFixed(4)}
        </span>
        <span className="text-xs text-zinc-500 dark:text-zinc-400">{namespaceName}</span>
        {item.subject_id && (
          <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-xs text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300">
            {item.subject_id}
          </span>
        )}
        {item.expires_at && new Date(item.expires_at) <= new Date() && (
          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800 dark:bg-amber-950 dark:text-amber-300">
            Expired
          </span>
        )}
      </div>
      <p className="mt-2 whitespace-pre-wrap text-sm text-zinc-800 dark:text-zinc-200">
        {item.content}
      </p>
      {item.tags.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {item.tags.map((tag) => (
            <span
              key={tag}
              className="rounded-full border border-zinc-200 px-2 py-0.5 text-xs text-zinc-500 dark:border-zinc-700 dark:text-zinc-400"
            >
              {tag}
            </span>
          ))}
        </div>
      )}
      <p className="mt-2 text-xs text-zinc-400 dark:text-zinc-500">
        {new Date(item.created_at).toLocaleString()}
      </p>
    </li>
  );
}
