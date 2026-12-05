"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";

import { ApiClientError, logout } from "@/lib/api-client";
import type { User } from "@/lib/types";

const NAV_ITEMS = [
  { href: "/dashboard", label: "Dashboard" },
  { href: "/apps", label: "Applications" },
  { href: "/memories", label: "Memories" },
  { href: "/activity", label: "Activity" },
  { href: "/docs", label: "Docs" },
] as const;

export function SiteHeader({ user }: { user: User }) {
  const pathname = usePathname();
  const router = useRouter();
  const [isSigningOut, setIsSigningOut] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleLogout() {
    setError(null);
    setIsSigningOut(true);
    try {
      await logout();
      router.push("/login");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to sign out.");
      setIsSigningOut(false);
    }
  }

  return (
    <header className="border-b border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-950">
      <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-3 px-6 py-4">
        <div className="flex items-center gap-6">
          <Link
            href="/dashboard"
            className="text-sm font-semibold tracking-tight text-zinc-950 dark:text-zinc-50"
          >
            ContextVault
          </Link>
          <nav aria-label="Primary" className="flex flex-wrap gap-1">
            {NAV_ITEMS.map((item) => {
              const isActive =
                pathname === item.href || pathname.startsWith(`${item.href}/`);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={isActive ? "page" : undefined}
                  className={`rounded-lg px-3 py-1.5 text-sm font-medium transition ${
                    isActive
                      ? "bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-950"
                      : "text-zinc-600 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-900"
                  }`}
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>
        </div>
        <div className="flex items-center gap-3">
          <span className="hidden text-sm text-zinc-500 sm:inline dark:text-zinc-400">
            {user.email}
          </span>
          <button
            type="button"
            onClick={handleLogout}
            disabled={isSigningOut}
            className="rounded-lg border border-zinc-300 px-3 py-1.5 text-sm font-medium text-zinc-800 transition hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:text-zinc-200 dark:hover:bg-zinc-900"
          >
            {isSigningOut ? "Signing out..." : "Sign out"}
          </button>
        </div>
      </div>
      {error && (
        <p
          role="alert"
          className="mx-auto w-full max-w-6xl px-6 pb-3 text-sm text-red-600 dark:text-red-400"
        >
          {error}
        </p>
      )}
    </header>
  );
}
