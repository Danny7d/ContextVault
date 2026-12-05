"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  BookOpen,
  Boxes,
  Database,
  LayoutDashboard,
  LogOut,
} from "lucide-react";
import { useState } from "react";

import { ApiClientError, logout } from "@/lib/api-client";
import type { User } from "@/lib/types";

const NAV_ITEMS = [
  { href: "/dashboard", label: "Dashboard", icon: LayoutDashboard },
  { href: "/apps", label: "Applications", icon: Boxes },
  { href: "/memories", label: "Memories", icon: Database },
  { href: "/activity", label: "Activity", icon: Activity },
  { href: "/docs", label: "Docs", icon: BookOpen },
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

  const initial = user.email.charAt(0).toUpperCase();

  return (
    <header className="sticky top-0 z-40 border-b border-zinc-200/70 bg-white/80 backdrop-blur-md dark:border-zinc-800/70 dark:bg-zinc-950/80">
      <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-3 px-6 py-3">
        <div className="flex items-center gap-6">
          <Link href="/dashboard" className="flex items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-violet-600 text-white">
              <Database className="h-4 w-4" />
            </span>
            <span className="text-sm font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
              ContextVault
            </span>
          </Link>
          <nav aria-label="Primary" className="flex flex-wrap gap-1">
            {NAV_ITEMS.map((item) => {
              const isActive =
                pathname === item.href || pathname.startsWith(`${item.href}/`);
              const Icon = item.icon;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  aria-current={isActive ? "page" : undefined}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition ${
                    isActive
                      ? "bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-950"
                      : "text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-900 dark:hover:text-zinc-100"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {item.label}
                </Link>
              );
            })}
          </nav>
        </div>
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2.5">
            <span className="flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-br from-indigo-500 to-violet-600 text-xs font-bold text-white">
              {initial}
            </span>
            <span className="hidden max-w-[180px] truncate text-sm text-zinc-500 sm:inline dark:text-zinc-400">
              {user.email}
            </span>
          </div>
          <button
            type="button"
            onClick={handleLogout}
            disabled={isSigningOut}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-300 px-3 py-1.5 text-sm font-medium text-zinc-800 transition hover:bg-zinc-100 disabled:opacity-50 dark:border-zinc-700 dark:text-zinc-200 dark:hover:bg-zinc-900"
          >
            <LogOut className="h-3.5 w-3.5" />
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
