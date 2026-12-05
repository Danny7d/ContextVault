"use client";

import Link from "next/link";
import {
  Activity,
  Bot,
  Boxes,
  Database,
  KeyRound,
  Layers,
  LayoutDashboard,
  Timer,
} from "lucide-react";
import { useEffect, useState } from "react";

import { SiteHeader } from "@/components/site-header";
import {
  ApiClientError,
  getDashboardSummary,
  getMe,
} from "@/lib/api-client";
import type { DashboardSummary, User } from "@/lib/types";

function StatCard({
  label,
  value,
  hint,
  icon: Icon,
  accent,
}: {
  label: string;
  value: string;
  hint?: string;
  icon?: React.ComponentType<{ className?: string }>;
  accent?: "indigo" | "red";
}) {
  const iconWrap =
    accent === "red"
      ? "bg-red-100 text-red-600 dark:bg-red-950 dark:text-red-400"
      : accent === "indigo"
        ? "bg-indigo-100 text-indigo-600 dark:bg-indigo-950 dark:text-indigo-300"
        : "bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-400";
  return (
    <div className="rounded-2xl border border-zinc-200 bg-white p-5 shadow-sm transition hover:shadow-md dark:border-zinc-800 dark:bg-zinc-950">
      <div className="flex items-center justify-between">
        <p className="text-xs font-medium uppercase tracking-wider text-zinc-500 dark:text-zinc-400">
          {label}
        </p>
        {Icon && (
          <span className={`flex h-8 w-8 items-center justify-center rounded-lg ${iconWrap}`}>
            <Icon className="h-4 w-4" />
          </span>
        )}
      </div>
      <p className="mt-2 text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
        {value}
      </p>
      {hint && <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">{hint}</p>}
    </div>
  );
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

export default function DashboardPage() {
  const [user, setUser] = useState<User | null>(null);
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [unauthorized, setUnauthorized] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([getMe(controller.signal), getDashboardSummary(controller.signal)])
      .then(([session, data]) => {
        setUser(session.user);
        setSummary(data);
        setError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (err instanceof ApiClientError && err.status === 401) {
          setUnauthorized(true);
        } else {
          setError(
            err instanceof ApiClientError ? err.detail : "Failed to load dashboard.",
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIsLoading(false);
        }
      });
    return () => controller.abort();
  }, []);

  if (isLoading) {
    return (
      <div className="min-h-screen bg-zinc-50 dark:bg-black">
        <main className="mx-auto w-full max-w-6xl px-6 py-12">
          <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading dashboard...</p>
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
            Sign in to view your ContextVault dashboard.
          </p>
          <div className="mt-6 flex gap-3">
            <Link
              href="/login"
              className="rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              Sign in
            </Link>
            <Link
              href="/register"
              className="rounded-lg border border-zinc-300 px-4 py-2 text-sm font-medium text-zinc-900 hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-100 dark:hover:bg-zinc-900"
            >
              Create account
            </Link>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-zinc-50 dark:bg-black">
      <SiteHeader user={user} />
      <main className="mx-auto w-full max-w-6xl space-y-8 px-6 py-10">
        <div className="flex items-center gap-3">
          <span className="flex h-11 w-11 items-center justify-center rounded-xl bg-indigo-100 text-indigo-600 dark:bg-indigo-950 dark:text-indigo-300">
            <LayoutDashboard className="h-5.5 w-5.5" />
          </span>
          <div>
            <h1 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
              Dashboard
            </h1>
            <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
              Overview of your applications, agents, memories, and API activity.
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
          <>
            <section aria-label="Resource totals" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
              <StatCard label="Applications" value={String(summary.applications)} icon={Boxes} />
              <StatCard label="Namespaces" value={String(summary.namespaces)} icon={Layers} />
              <StatCard
                label="Agents"
                value={String(summary.agents)}
                hint={`${summary.active_agents} active`}
                icon={Bot}
              />
              <StatCard label="Memories" value={String(summary.memories)} icon={Database} accent="indigo" />
              <StatCard label="API keys" value={String(summary.api_keys)} icon={KeyRound} />
            </section>

            <section aria-label="API activity last 24 hours" className="grid gap-4 sm:grid-cols-3">
              <StatCard
                label="Requests (24h)"
                value={String(summary.requests_24h)}
                icon={Activity}
              />
              <StatCard
                label="Errors (24h)"
                value={String(summary.errors_24h)}
                accent={summary.errors_24h > 0 ? "red" : undefined}
                icon={Activity}
                hint={
                  summary.requests_24h > 0
                    ? `${((summary.errors_24h / summary.requests_24h) * 100).toFixed(1)}% error rate`
                    : undefined
                }
              />
              <StatCard
                label="Avg latency (24h)"
                value={
                  summary.avg_latency_ms_24h !== null
                    ? `${summary.avg_latency_ms_24h} ms`
                    : "—"
                }
                icon={Timer}
              />
            </section>

            <section className="rounded-2xl border border-zinc-200 bg-white shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
              <div className="flex items-center justify-between border-b border-zinc-200 px-6 py-4 dark:border-zinc-800">
                <h2 className="text-lg font-semibold text-zinc-950 dark:text-zinc-50">
                  Recent API activity
                </h2>
                <Link
                  href="/activity"
                  className="text-sm font-medium text-indigo-600 hover:text-indigo-500 dark:text-indigo-400"
                >
                  View all
                </Link>
              </div>
              {summary.recent_activity.length === 0 ? (
                <div className="flex flex-col items-center gap-2 px-6 py-10 text-center">
                  <Activity className="h-8 w-8 text-zinc-300 dark:text-zinc-600" />
                  <p className="text-sm text-zinc-500 dark:text-zinc-400">
                    No machine API calls recorded yet. Activity appears here once your agents
                    start using their API keys.
                  </p>
                  <Link
                    href="/docs"
                    className="text-sm font-medium text-indigo-600 hover:text-indigo-500 dark:text-indigo-400"
                  >
                    See the integration guide →
                  </Link>
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-zinc-200 text-xs uppercase tracking-wider text-zinc-500 dark:border-zinc-800 dark:text-zinc-400">
                        <th scope="col" className="px-6 py-3 font-medium">Time</th>
                        <th scope="col" className="px-6 py-3 font-medium">Application</th>
                        <th scope="col" className="px-6 py-3 font-medium">Agent</th>
                        <th scope="col" className="px-6 py-3 font-medium">Request</th>
                        <th scope="col" className="px-6 py-3 font-medium">Status</th>
                        <th scope="col" className="px-6 py-3 font-medium">Latency</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-zinc-200 dark:divide-zinc-800">
                      {summary.recent_activity.map((item) => (
                        <tr key={item.id}>
                          <td className="whitespace-nowrap px-6 py-3 text-zinc-600 dark:text-zinc-400">
                            {new Date(item.created_at).toLocaleString()}
                          </td>
                          <td className="px-6 py-3 text-zinc-900 dark:text-zinc-100">
                            {item.application_name}
                          </td>
                          <td className="px-6 py-3 text-zinc-600 dark:text-zinc-400">
                            {item.agent_name ?? "—"}
                          </td>
                          <td className="px-6 py-3">
                            <span className="font-mono text-xs text-zinc-700 dark:text-zinc-300">
                              {item.method} {item.path}
                            </span>
                          </td>
                          <td className="px-6 py-3">
                            <span
                              className={`rounded-full px-2 py-0.5 text-xs font-medium ${statusCodeClass(item.status_code)}`}
                            >
                              {item.status_code}
                            </span>
                          </td>
                          <td className="px-6 py-3 text-zinc-600 dark:text-zinc-400">
                            {item.latency_ms} ms
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </>
        )}
      </main>
    </div>
  );
}
