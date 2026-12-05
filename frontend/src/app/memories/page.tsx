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
  if (!localValue) return undefined;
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
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") return;
        if (err instanceof ApiClientError && err.status === 401) setUnauthorized(true);
        else setError(err instanceof ApiClientError ? err.detail : "Failed to load memories page.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setIsLoadingMeta(false);
      });
    return () => controller.abort();
  }, []);

  const namespaceOptions = useMemo(() => {
    if (!appliedFilters.applicationId) return Object.values(namespacesByApp).flat();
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
        if (err instanceof DOMException && err.name === "AbortError") return;
        setError(err instanceof ApiClientError ? err.detail : "Failed to load memories.");
      } finally {
        if (!signal?.aborted) setIsLoading(false);
      }
    },
    [appliedFilters, page],
  );

  const runSearch = useCallback(
    async (signal?: AbortSignal) => {
      if (!appliedSearchQuery.trim()) return;
      setIsLoading(true);
      setError(null);
      try {
        const tags = appliedFilters.tags.split(",").map((t) => t.trim()).filter(Boolean);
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
        if (err instanceof DOMException && err.name === "AbortError") return;
        setError(err instanceof ApiClientError ? err.detail : "Search failed.");
      } finally {
        if (!signal?.aborted) setIsLoading(false);
      }
    },
    [appliedFilters, appliedSearchQuery, page],
  );

  useEffect(() => {
    if (!user || isLoadingMeta) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      if (mode === "browse") void loadBrowse(controller.signal);
      else void runSearch(controller.signal);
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
    if (mode === "search") setAppliedSearchQuery(searchQuery);
  }

  function handleSearchSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setMode("search");
    setAppliedFilters(filters);
    setAppliedSearchQuery(searchQuery);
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
          <h1 className="text-2xl font-semibold text-zinc-950 dark:text-zinc-50">Authentication required</h1>
          <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">Sign in to browse stored memories.</p>
          <Link href="/login" className="mt-6 inline-block rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200">
            Sign in
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-zinc-50 dark:bg-black">
      <SiteHeader user={user} />
      <main className="mx-auto w-full max-w-6xl space-y-6 px-6 py-10">
        <div className="flex items-center gap-3">
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <Database className="h-5.5 w-5.5" />
          </span>
          <div>
            <h1 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">Memory Explorer</h1>
            <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
              Browse and search memories across your applications.
            </p>
          </div>
        </div>

        {error && (
          <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300">
            {error}
          </p>
        )}

        <section className="rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <form onSubmit={handleApplyFilters} className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4" aria-label="Memory filters">
            <div>
              <label htmlFor="mem-app" className="block text-sm font-medium">Application</label>
              <select id="mem-app" value={filters.applicationId} onChange={(e) => setFilters((f) => ({ ...f, applicationId: e.target.value, namespaceId: "" }))} className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700">
                <option value="">All applications</option>
                {applications.map((app) => (
                  <option key={app.id} value={app.id}>{app.name}</option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="mem-ns" className="block text-sm font-medium">Namespace</label>
              <select id="mem-ns" value={filters.namespaceId} onChange={(e) => setFilters((f) => ({ ...f, namespaceId: e.target.value }))} className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700">
                <option value="">All namespaces</option>
                {namespaceOptions.map((ns) => (
                  <option key={ns.id} value={ns.id}>{ns.name}</option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="mem-subject" className="block text-sm font-medium">Subject ID</label>
              <input id="mem-subject" type="text" value={filters.subjectId} onChange={(e) => setFilters((f) => ({ ...f, subjectId: e.target.value }))} placeholder="cust_123" className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700" />
            </div>
            <div className="flex items-end">
              <button type="submit" className="rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200">
                Apply filters
              </button>
            </div>
          </form>
          <form onSubmit={handleSearchSubmit} className="mt-4 flex gap-2">
            <input id="mem-search" type="search" value={searchQuery} onChange={(e) => setSearchQuery(e.target.value)} placeholder="Semantic + full-text search..." className="flex-1 rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700" />
            <button type="submit" disabled={!searchQuery.trim()} className="rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200">
              Search
            </button>
          </form>
        </section>

        <section className="rounded-2xl border border-zinc-200 bg-white shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <div className="border-b border-zinc-200 px-6 py-4 dark:border-zinc-800">
            <h2 className="text-lg font-semibold text-zinc-950 dark:text-zinc-50">
              {mode === "search" ? `Search results (${total})` : `Memories (${total})`}
            </h2>
          </div>
          {isLoading ? (
            <p className="px-6 py-8 text-sm text-zinc-500 dark:text-zinc-400">Loading...</p>
          ) : mode === "search" ? (
            !searchResults || searchResults.items.length === 0 ? (
              <p className="px-6 py-8 text-sm text-zinc-500 dark:text-zinc-400">
                {appliedSearchQuery ? "No memories matched your search." : "Enter a search query above."}
              </p>
            ) : (
              <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
                {searchResults.items.map((item) => (
                  <li key={item.memory_id} className="px-6 py-4">
                    <p className="text-sm text-zinc-900 dark:text-zinc-100">{item.content}</p>
                    <p className="mt-1 text-xs text-zinc-500">score: {item.relevance_score?.toFixed(4)}</p>
                  </li>
                ))}
              </ul>
            )
          ) : memories.length === 0 ? (
            <p className="px-6 py-8 text-sm text-zinc-500 dark:text-zinc-400">No memories found.</p>
          ) : (
            <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
              {memories.map((m) => {
                const badge = statusBadge(m);
                return (
                  <li key={m.id} className="px-6 py-4">
                    <div className="flex items-start justify-between gap-3">
                      <p className="text-sm text-zinc-900 dark:text-zinc-100">{m.content}</p>
                      <span className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-medium ${badge.className}`}>{badge.label}</span>
                    </div>
                    <p className="mt-1 text-xs text-zinc-500">{new Date(m.created_at).toLocaleString()}</p>
                  </li>
                );
              })}
            </ul>
          )}
          {(memories.length > 0 || (searchResults && searchResults.items.length > 0)) && (
            <div className="flex items-center justify-between border-t border-zinc-200 px-6 py-4 dark:border-zinc-800">
              <p className="text-sm text-zinc-500">Page {page + 1} · {total} total</p>
              <div className="flex gap-2">
                <button type="button" disabled={page === 0 || isLoading} onClick={() => setPage((p) => Math.max(0, p - 1))} className="rounded-lg border border-zinc-300 px-3 py-1.5 text-sm disabled:opacity-50 dark:border-zinc-700">Previous</button>
                <button type="button" disabled={!hasMore || isLoading} onClick={() => setPage((p) => p + 1)} className="rounded-lg border border-zinc-300 px-3 py-1.5 text-sm disabled:opacity-50 dark:border-zinc-700">Next</button>
              </div>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
