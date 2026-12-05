"use client";

import Link from "next/link";
import { Activity } from "lucide-react";
import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";

import { SiteHeader } from "@/components/site-header";
import {
  ApiClientError,
  getMe,
  getUsageSummary,
  listAgents,
  listApplications,
  listUsageLogs,
} from "@/lib/api-client";
import type {
  Agent,
  Application,
  UsageLogItem,
  UsageSummary,
  User,
} from "@/lib/types";

const PAGE_SIZE = 25;

interface UsageFilters {
  applicationId: string;
  agentId: string;
  status: string;
  createdAfter: string;
  createdBefore: string;
}

const EMPTY_FILTERS: UsageFilters = {
  applicationId: "",
  agentId: "",
  status: "",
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

function statusCodeClass(code: number): string {
  if (code >= 500) {
    return "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300";
  }
  if (code >= 400) {
    return "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300";
  }
  return "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300";
}

export default function ActivityPage() {
  const [user, setUser] = useState<User | null>(null);
  const [applications, setApplications] = useState<Application[]>([]);
  const [agentsByApp, setAgentsByApp] = useState<Record<string, Agent[]>>({});
  const [isLoadingMeta, setIsLoadingMeta] = useState(true);

  const [filters, setFilters] = useState<UsageFilters>(EMPTY_FILTERS);
  const [appliedFilters, setAppliedFilters] = useState<UsageFilters>(EMPTY_FILTERS);

  const [logs, setLogs] = useState<UsageLogItem[]>([]);
  const [summary, setSummary] = useState<UsageSummary | null>(null);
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
        const agentEntries = await Promise.all(
          apps.items.map(async (app) => {
            try {
              const agents = await listAgents(app.id, controller.signal);
              return [app.id, agents.items] as const;
            } catch {
              return [app.id, [] as Agent[]] as const;
            }
          }),
        );
        setAgentsByApp(Object.fromEntries(agentEntries));
        setError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (err instanceof ApiClientError && err.status === 401) {
          setUnauthorized(true);
        } else {
          setError(err instanceof ApiClientError ? err.detail : "Failed to load activity page.");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIsLoadingMeta(false);
        }
      });
    return () => controller.abort();
  }, []);

  const agentOptions = useMemo(() => {
    if (!appliedFilters.applicationId) {
      return Object.values(agentsByApp).flat();
    }
    return agentsByApp[appliedFilters.applicationId] ?? [];
  }, [agentsByApp, appliedFilters.applicationId]);

  const filterParams = useMemo(
    () => ({
      application_id: appliedFilters.applicationId || undefined,
      agent_id: appliedFilters.agentId || undefined,
      status: appliedFilters.status || undefined,
      created_after: toIsoDateTime(appliedFilters.createdAfter),
      created_before: toIsoDateTime(appliedFilters.createdBefore),
    }),
    [appliedFilters],
  );

  const loadData = useCallback(
    async (signal?: AbortSignal) => {
      setIsLoading(true);
      setError(null);
      try {
        const [logsResult, summaryResult] = await Promise.all([
          listUsageLogs(
            { ...filterParams, limit: PAGE_SIZE, offset: page * PAGE_SIZE },
            signal,
          ),
          getUsageSummary(filterParams, signal),
        ]);
        setLogs(logsResult.items);
        setTotal(logsResult.total);
        setHasMore(logsResult.has_more);
        setSummary(summaryResult);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setError(err instanceof ApiClientError ? err.detail : "Failed to load usage logs.");
      } finally {
        if (!signal?.aborted) {
          setIsLoading(false);
        }
      }
    },
    [filterParams, page],
  );

  useEffect(() => {
    if (!user || isLoadingMeta) {
      return;
    }
    const controller = new AbortController();
    const timer = setTimeout(() => void loadData(controller.signal), 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [user, isLoadingMeta, loadData]);

  function handleApplyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAppliedFilters(filters);
    setPage(0);
  }

  if (isLoadingMeta) {
    return (
      <div className="min-h-screen bg-zinc-50 dark:bg-black">
        <main className="mx-auto w-full max-w-6xl px-6 py-12">
          <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading activity...</p>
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
            Sign in to view API activity.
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

  return (
    <div className="min-h-screen bg-zinc-50 dark:bg-black">
      <SiteHeader user={user} />
      <main className="mx-auto w-full max-w-6xl space-y-6 px-6 py-10">
        <div className="flex items-center gap-3">
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-indigo-100 text-indigo-600 dark:bg-indigo-950 dark:text-indigo-300">
            <Activity className="h-5.5 w-5.5" />
          </span>
          <div>
            <h1 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
              API Activity
            </h1>
            <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
              Machine data-plane request logs for your applications.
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

        {summary && (
          <section
            aria-label="Usage summary"
            className="grid gap-4 sm:grid-cols-3"
          >
            <div className="rounded-2xl border border-zinc-200 bg-white p-5 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
              <p className="text-xs font-medium uppercase tracking-wider text-zinc-500 dark:text-zinc-400">
                Requests
              </p>
              <p className="mt-2 text-2xl font-semibold text-zinc-950 dark:text-zinc-50">
                {summary.total_requests}
              </p>
            </div>
            <div className="rounded-2xl border border-zinc-200 bg-white p-5 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
              <p className="text-xs font-medium uppercase tracking-wider text-zinc-500 dark:text-zinc-400">
                Errors (4xx/5xx)
              </p>
              <p className="mt-2 text-2xl font-semibold text-red-600 dark:text-red-400">
                {summary.error_count}
              </p>
            </div>
            <div className="rounded-2xl border border-zinc-200 bg-white p-5 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
              <p className="text-xs font-medium uppercase tracking-wider text-zinc-500 dark:text-zinc-400">
                Avg latency
              </p>
              <p className="mt-2 text-2xl font-semibold text-zinc-950 dark:text-zinc-50">
                {summary.avg_latency_ms !== null ? `${summary.avg_latency_ms} ms` : "—"}
              </p>
            </div>
          </section>
        )}

        <section className="rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <form
            onSubmit={handleApplyFilters}
            className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5"
            aria-label="Usage filters"
          >
            <div>
              <label htmlFor="usage-app" className="block text-sm font-medium">
                Application
              </label>
              <select
                id="usage-app"
                value={filters.applicationId}
                onChange={(e) =>
                  setFilters((f) => ({ ...f, applicationId: e.target.value, agentId: "" }))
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
              <label htmlFor="usage-agent" className="block text-sm font-medium">
                Agent
              </label>
              <select
                id="usage-agent"
                value={filters.agentId}
                onChange={(e) => setFilters((f) => ({ ...f, agentId: e.target.value }))}
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              >
                <option value="">All agents</option>
                {agentOptions.map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="usage-status" className="block text-sm font-medium">
                Status
              </label>
              <select
                id="usage-status"
                value={filters.status}
                onChange={(e) => setFilters((f) => ({ ...f, status: e.target.value }))}
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              >
                <option value="">All statuses</option>
                <option value="2xx">2xx success</option>
                <option value="4xx">4xx client errors</option>
                <option value="5xx">5xx server errors</option>
                <option value="error">All errors (4xx + 5xx)</option>
              </select>
            </div>
            <div>
              <label htmlFor="usage-after" className="block text-sm font-medium">
                From
              </label>
              <input
                id="usage-after"
                type="datetime-local"
                value={filters.createdAfter}
                onChange={(e) => setFilters((f) => ({ ...f, createdAfter: e.target.value }))}
                className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
              />
            </div>
            <div className="flex items-end gap-2">
              <div className="flex-1">
                <label htmlFor="usage-before" className="block text-sm font-medium">
                  To
                </label>
                <input
                  id="usage-before"
                  type="datetime-local"
                  value={filters.createdBefore}
                  onChange={(e) => setFilters((f) => ({ ...f, createdBefore: e.target.value }))}
                  className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
                />
              </div>
              <button
                type="submit"
                className="rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
              >
                Apply
              </button>
            </div>
          </form>
        </section>

        <section className="overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          {isLoading ? (
            <p className="px-6 py-10 text-sm text-zinc-500 dark:text-zinc-400">Loading logs...</p>
          ) : logs.length === 0 ? (
            <div className="px-6 py-10 text-center">
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                No API requests recorded for the current filters.
              </p>
              <p className="mt-1 text-xs text-zinc-400 dark:text-zinc-500">
                Usage is logged automatically for every authenticated agent API call.
              </p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-zinc-200 text-xs uppercase tracking-wider text-zinc-500 dark:border-zinc-800 dark:text-zinc-400">
                    <th scope="col" className="px-6 py-3 font-medium">Timestamp</th>
                    <th scope="col" className="px-6 py-3 font-medium">Application</th>
                    <th scope="col" className="px-6 py-3 font-medium">Agent</th>
                    <th scope="col" className="px-6 py-3 font-medium">Method</th>
                    <th scope="col" className="px-6 py-3 font-medium">Endpoint</th>
                    <th scope="col" className="px-6 py-3 font-medium">Status</th>
                    <th scope="col" className="px-6 py-3 font-medium">Latency</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-200 dark:divide-zinc-800">
                  {logs.map((log) => (
                    <tr key={log.id}>
                      <td className="whitespace-nowrap px-6 py-3 text-zinc-600 dark:text-zinc-400">
                        {new Date(log.created_at).toLocaleString()}
                      </td>
                      <td className="px-6 py-3 text-zinc-900 dark:text-zinc-100">
                        {log.application_name}
                      </td>
                      <td className="px-6 py-3 text-zinc-600 dark:text-zinc-400">
                        {log.agent_name ?? "—"}
                      </td>
                      <td className="px-6 py-3">
                        <span className="rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-xs text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                          {log.method}
                        </span>
                      </td>
                      <td className="max-w-[16rem] truncate px-6 py-3 font-mono text-xs text-zinc-700 dark:text-zinc-300">
                        {log.path}
                      </td>
                      <td className="px-6 py-3">
                        <span
                          className={`rounded-full px-2 py-0.5 text-xs font-medium ${statusCodeClass(log.status_code)}`}
                        >
                          {log.status_code}
                        </span>
                      </td>
                      <td className="px-6 py-3 text-zinc-600 dark:text-zinc-400">
                        {log.latency_ms} ms
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {logs.length > 0 && (
            <div className="flex items-center justify-between border-t border-zinc-200 px-6 py-4 dark:border-zinc-800">
              <p className="text-sm text-zinc-500 dark:text-zinc-400">
                Page {page + 1} · showing {logs.length} of {total}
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
