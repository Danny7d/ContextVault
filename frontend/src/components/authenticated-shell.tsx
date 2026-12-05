"use client";

import Link from "next/link";
import { type ReactNode, useEffect, useState } from "react";

import { SiteHeader } from "@/components/site-header";
import { ApiClientError, getMe } from "@/lib/api-client";
import type { User } from "@/lib/types";

interface AuthenticatedShellProps {
  children: (user: User) => ReactNode;
  /** Optional content rendered while the session is being resolved. */
  loadingFallback?: ReactNode;
}

/**
 * Shared control-plane shell: resolves the human session, renders the site
 * header, and gates children behind authentication. Data-plane API keys are
 * never involved — this only uses the HttpOnly session cookie via getMe().
 */
export function AuthenticatedShell({
  children,
  loadingFallback,
}: AuthenticatedShellProps) {
  const [user, setUser] = useState<User | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [unauthorized, setUnauthorized] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    getMe(controller.signal)
      .then((session) => setUser(session.user))
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        if (err instanceof ApiClientError && err.status === 401) {
          setUnauthorized(true);
        } else {
          setUnauthorized(true);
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
      loadingFallback ?? (
        <div className="min-h-screen bg-zinc-50 px-6 py-12 dark:bg-black">
          <main className="mx-auto w-full max-w-6xl">
            <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading...</p>
          </main>
        </div>
      )
    );
  }

  if (unauthorized || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-zinc-50 px-6 dark:bg-black">
        <div className="w-full max-w-md rounded-xl border border-zinc-200 bg-white p-8 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
          <h1 className="text-2xl font-semibold text-zinc-950 dark:text-zinc-50">
            Authentication required
          </h1>
          <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">
            Sign in to manage your ContextVault control plane.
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
      {children(user)}
    </div>
  );
}
