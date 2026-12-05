"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useState } from "react";

import {
  ApiClientError,
  createApplication,
  getMe,
  listApplications,
  logout,
} from "@/lib/api-client";
import type { Application, User } from "@/lib/types";

export default function ApplicationsPage() {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [applications, setApplications] = useState<Application[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [isCreating, setIsCreating] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([getMe(controller.signal), listApplications(controller.signal)])
      .then(([session, apps]) => {
        setUser(session.user);
        setApplications(apps.items);
        setError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (err instanceof ApiClientError && err.status === 401) {
          setUser(null);
        } else {
          setError(err instanceof ApiClientError ? err.detail : "Failed to load applications.");
        }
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

  async function handleLogout() {
    setError(null);
    try {
      await logout();
      router.push("/login");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to sign out.");
    }
  }

  if (isLoading) {
    return (
      <main className="mx-auto w-full max-w-4xl px-6 py-12">
        <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading applications...</p>
      </main>
    );
  }

  if (!user) {
    return (
      <main className="mx-auto flex min-h-screen w-full max-w-md flex-col justify-center px-6 py-12">
        <div className="rounded-xl border border-zinc-200 bg-white p-8 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <h1 className="text-2xl font-semibold text-zinc-950 dark:text-zinc-50">
            Authentication required
          </h1>
          <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
            Sign in to manage applications, namespaces, agents, and API keys.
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
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-4xl space-y-8 px-6 py-10">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-200 pb-6 dark:border-zinc-800">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-zinc-500">
            Control Plane
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
            Applications
          </h1>
          <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
            Signed in as <span className="font-medium">{user.email}</span>
          </p>
        </div>
        <button
          type="button"
          onClick={handleLogout}
          className="rounded-lg border border-zinc-300 px-3.5 py-2 text-sm font-medium text-zinc-800 transition hover:bg-zinc-100 dark:border-zinc-700 dark:text-zinc-200 dark:hover:bg-zinc-900"
        >
          Sign out
        </button>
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
