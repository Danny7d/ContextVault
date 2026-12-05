"use client";

import Link from "next/link";
import { type FormEvent, useEffect, useState } from "react";

import { AuthenticatedShell } from "@/components/authenticated-shell";
import { ApiClientError, createApplication, listApplications } from "@/lib/api-client";
import type { Application } from "@/lib/types";

export default function ApplicationsPage() {
  return (
    <AuthenticatedShell>{() => <ApplicationsContent />}</AuthenticatedShell>
  );
}

function ApplicationsContent() {
  const [applications, setApplications] = useState<Application[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [isCreating, setIsCreating] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    listApplications(controller.signal)
      .then((apps) => {
        setApplications(apps.items);
        setError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setError(err instanceof ApiClientError ? err.detail : "Failed to load applications.");
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIsLoading(false);
        }
      });
    return () => controller.abort();
  }, []);

  async function handleCreateApp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setIsCreating(true);
    try {
      const created = await createApplication({
        name,
        slug: slug.trim() ? slug.trim() : undefined,
      });
      setName("");
      setSlug("");
      setApplications((prev) => [created, ...prev]);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to create application.");
    } finally {
      setIsCreating(false);
    }
  }

  if (isLoading) {
    return (
      <main className="mx-auto w-full max-w-4xl px-6 py-12">
        <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading applications...</p>
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-4xl space-y-8 px-6 py-10">
      <header className="border-b border-zinc-200 pb-6 dark:border-zinc-800">
        <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">
          Control Plane
        </p>
        <h1 className="mt-1 text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
          Applications
        </h1>
        <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
          Isolated tenants containing namespaces, agents, API keys, and memories.
        </p>
      </header>

      {error && (
        <p
          role="alert"
          className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300"
        >
          {error}
        </p>
      )}

      <section className="rounded-xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <h2 id="create-app-heading" className="text-lg font-semibold text-zinc-950 dark:text-zinc-50">
          Create application
        </h2>
        <form
          onSubmit={handleCreateApp}
          aria-labelledby="create-app-heading"
          className="mt-4 grid gap-4 sm:grid-cols-3"
        >
          <div>
            <label
              htmlFor="app-name"
              className="block text-sm font-medium text-zinc-700 dark:text-zinc-300"
            >
              Name <span aria-hidden="true">*</span>
            </label>
            <input
              id="app-name"
              name="name"
              type="text"
              required
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="Customer Support Memory"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-zinc-900 dark:border-zinc-700 dark:focus:border-zinc-100"
            />
          </div>
          <div>
            <label
              htmlFor="app-slug"
              className="block text-sm font-medium text-zinc-700 dark:text-zinc-300"
            >
              Slug (optional)
            </label>
            <input
              id="app-slug"
              name="slug"
              type="text"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              value={slug}
              onChange={(event) => setSlug(event.target.value)}
              placeholder="customer-support-memory"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm outline-none focus:border-zinc-900 dark:border-zinc-700 dark:focus:border-zinc-100"
            />
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={isCreating}
              className="w-full rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {isCreating ? "Creating..." : "Create application"}
            </button>
          </div>
        </form>
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold text-zinc-950 dark:text-zinc-50">
          Your applications ({applications.length})
        </h2>
        {applications.length === 0 ? (
          <p className="rounded-xl border border-dashed border-zinc-300 p-6 text-sm text-zinc-600 dark:border-zinc-700 dark:text-zinc-400">
            No applications yet. Create one above to configure namespaces and AI agents.
          </p>
        ) : (
          <ul className="grid gap-3 sm:grid-cols-2">
            {applications.map((app) => (
              <li
                key={app.id}
                className="rounded-xl border border-zinc-200 bg-white p-5 shadow-sm transition hover:border-zinc-400 dark:border-zinc-800 dark:bg-zinc-950 dark:hover:border-zinc-600"
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <h3 className="font-medium text-zinc-950 dark:text-zinc-50">{app.name}</h3>
                    <p className="mt-0.5 font-mono text-xs text-zinc-500">{app.slug}</p>
                  </div>
                  <Link
                    href={`/apps/${app.id}`}
                    className="rounded-lg bg-zinc-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
                  >
                    Open
                  </Link>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </main>
  );
}
