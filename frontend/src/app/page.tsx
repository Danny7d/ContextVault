import Link from "next/link";
import {
  ArrowRight,
  BookOpen,
  Brain,
  Database,
  KeyRound,
  Layers,
  Search,
  ShieldCheck,
  Zap,
} from "lucide-react";

import { PourScroll } from "@/components/pour-scroll";

const FEATURES = [
  {
    icon: Brain,
    title: "Long-term agent memory",
    description:
      "Store durable facts, preferences, and context your agents accumulate over time — not just the current session.",
  },
  {
    icon: Search,
    title: "Hybrid retrieval",
    description:
      "pgvector semantic search fused with PostgreSQL full-text via Reciprocal Rank Fusion. Exact keywords and paraphrases both hit.",
  },
  {
    icon: ShieldCheck,
    title: "Least-privilege agents",
    description:
      "Every agent gets explicit per-namespace read/write/delete permissions. Nothing is accessible by default.",
  },
  {
    icon: KeyRound,
    title: "Secure API keys",
    description:
      "HMAC-SHA256 hashed credentials shown exactly once. Scoped, expirable, revocable — never stored in your frontend.",
  },
  {
    icon: Layers,
    title: "Tenant isolation",
    description:
      "Applications are hard boundaries enforced by composite foreign keys and ownership checks at every layer.",
  },
  {
    icon: Zap,
    title: "Production-ready plumbing",
    description:
      "Idempotent writes, optimistic locking, atomic rate limiting, usage analytics, and hybrid embeddings out of the box.",
  },
];

const STEPS = [
  {
    step: "01",
    title: "Create an application",
    description: "Sign up, then create an application — your isolated tenant for agents and memories.",
  },
  {
    step: "02",
    title: "Add namespaces & agents",
    description: "Partition memory into namespaces and create machine identities for your workloads.",
  },
  {
    step: "03",
    title: "Grant permissions & issue a key",
    description: "Give each agent explicit namespace access, then issue a one-time API key.",
  },
  {
    step: "04",
    title: "Store & search memories",
    description: "Call the REST API from your backend — embeddings and hybrid search are automatic.",
  },
];

export default function Home() {
  return (
    <div className="flex flex-1 flex-col bg-zinc-50 dark:bg-black">
      <PourScroll />

      {/* Nav */}
      <header className="border-b border-zinc-200/70 bg-white/80 backdrop-blur dark:border-zinc-800/70 dark:bg-zinc-950/80">
        <div className="mx-auto flex w-full max-w-6xl items-center justify-between px-6 py-4">
          <Link href="/" className="flex items-center gap-2">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-violet-600 text-white">
              <Database className="h-4 w-4" />
            </span>
            <span className="text-sm font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
              ContextVault
            </span>
          </Link>
          <nav className="flex items-center gap-2 text-sm">
            <Link
              href="/docs"
              className="rounded-lg px-3 py-1.5 font-medium text-zinc-600 transition hover:bg-zinc-100 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-900 dark:hover:text-zinc-100"
            >
              Docs
            </Link>
            <Link
              href="/login"
              className="rounded-lg px-3 py-1.5 font-medium text-zinc-600 transition hover:bg-zinc-100 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-900 dark:hover:text-zinc-100"
            >
              Sign in
            </Link>
            <Link
              href="/register"
              className="rounded-lg bg-zinc-900 px-3.5 py-1.5 font-medium text-white transition hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              Get started
            </Link>
          </nav>
        </div>
      </header>

      {/* Hero */}
      <main className="flex flex-1 flex-col">
        <section className="relative overflow-hidden">
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_60%_50%_at_50%_-10%,rgba(99,102,241,0.15),transparent)] dark:bg-[radial-gradient(ellipse_60%_50%_at_50%_-10%,rgba(99,102,241,0.25),transparent)]"
          />
          <div className="relative mx-auto w-full max-w-6xl px-6 pb-20 pt-24 text-center">
            <div className="mx-auto inline-flex items-center gap-2 rounded-full border border-indigo-200 bg-indigo-50 px-3.5 py-1 text-xs font-medium text-indigo-700 dark:border-indigo-900 dark:bg-indigo-950/50 dark:text-indigo-300">
              <Zap className="h-3.5 w-3.5" />
              Memory infrastructure for AI agents
            </div>
            <h1 className="mx-auto mt-6 max-w-3xl text-4xl font-semibold tracking-tight text-zinc-950 sm:text-5xl dark:text-zinc-50">
              Give your agents a memory that{" "}
              <span className="bg-gradient-to-r from-indigo-500 to-violet-600 bg-clip-text text-transparent">
                actually persists
              </span>
            </h1>
            <p className="mx-auto mt-5 max-w-2xl text-lg text-zinc-600 dark:text-zinc-400">
              ContextVault is long-term memory infrastructure: namespaced storage, hybrid
              vector + full-text search, per-agent permissions, and a full control-plane
              dashboard — behind one clean API.
            </p>
            <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
              <Link
                href="/register"
                className="group inline-flex items-center gap-2 rounded-xl bg-zinc-900 px-6 py-3 text-sm font-medium text-white shadow-lg shadow-zinc-900/10 transition hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:shadow-none dark:hover:bg-zinc-200"
              >
                Start building free
                <ArrowRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" />
              </Link>
              <Link
                href="/docs"
                className="inline-flex items-center gap-2 rounded-xl border border-zinc-300 bg-white px-6 py-3 text-sm font-medium text-zinc-900 transition hover:bg-zinc-100 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-100 dark:hover:bg-zinc-900"
              >
                <BookOpen className="h-4 w-4" />
                Read the integration guide
              </Link>
            </div>
            <p className="mt-6 text-xs text-zinc-500 dark:text-zinc-500">
              No credit card required · API keys are server-side only · OpenAI or Gemini embeddings
            </p>
          </div>
        </section>

        {/* Features */}
        <section className="border-t border-zinc-200/70 bg-white dark:border-zinc-800/70 dark:bg-zinc-950">
          <div className="mx-auto w-full max-w-6xl px-6 py-20">
            <div className="mx-auto max-w-2xl text-center">
              <h2 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
                Everything an agent memory layer needs
              </h2>
              <p className="mt-3 text-zinc-600 dark:text-zinc-400">
                Not a vector DB wrapper — a complete control plane with auth, permissions,
                lifecycle management, and observability built in.
              </p>
            </div>
            <div className="mt-12 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
              {FEATURES.map((feature) => (
                <div
                  key={feature.title}
                  className="group rounded-2xl border border-zinc-200 bg-zinc-50/50 p-6 transition hover:border-indigo-300 hover:bg-white hover:shadow-md dark:border-zinc-800 dark:bg-zinc-900/30 dark:hover:border-indigo-800 dark:hover:bg-zinc-900"
                >
                  <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-100 text-indigo-600 transition group-hover:bg-indigo-600 group-hover:text-white dark:bg-indigo-950 dark:text-indigo-300 dark:group-hover:bg-indigo-500">
                    <feature.icon className="h-5 w-5" />
                  </div>
                  <h3 className="mt-4 font-semibold text-zinc-950 dark:text-zinc-50">
                    {feature.title}
                  </h3>
                  <p className="mt-2 text-sm leading-relaxed text-zinc-600 dark:text-zinc-400">
                    {feature.description}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* How it works */}
        <section className="border-t border-zinc-200/70 dark:border-zinc-800/70">
          <div className="mx-auto w-full max-w-6xl px-6 py-20">
            <div className="mx-auto max-w-2xl text-center">
              <h2 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
                Up and running in four steps
              </h2>
            </div>
            <div className="mt-12 grid gap-8 sm:grid-cols-2 lg:grid-cols-4">
              {STEPS.map((item, i) => (
                <div key={item.step} className="relative">
                  {i < STEPS.length - 1 && (
                    <div
                      aria-hidden="true"
                      className="absolute left-10 top-5 hidden h-px w-[calc(100%-2.5rem)] bg-gradient-to-r from-indigo-300 to-transparent lg:block dark:from-indigo-800"
                    />
                  )}
                  <div className="flex h-10 w-10 items-center justify-center rounded-full bg-gradient-to-br from-indigo-500 to-violet-600 text-sm font-bold text-white shadow-md shadow-indigo-500/25">
                    {item.step}
                  </div>
                  <h3 className="mt-4 font-semibold text-zinc-950 dark:text-zinc-50">
                    {item.title}
                  </h3>
                  <p className="mt-2 text-sm leading-relaxed text-zinc-600 dark:text-zinc-400">
                    {item.description}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* CTA */}
        <section className="border-t border-zinc-200/70 bg-zinc-900 dark:border-zinc-800 dark:bg-zinc-950">
          <div className="mx-auto w-full max-w-6xl px-6 py-20 text-center">
            <h2 className="text-3xl font-semibold tracking-tight text-white">
              Your agents are waiting for a memory.
            </h2>
            <p className="mx-auto mt-4 max-w-xl text-zinc-400">
              Create an account, issue your first API key, and store your first memory in
              under five minutes.
            </p>
            <div className="mt-8 flex flex-wrap items-center justify-center gap-3">
              <Link
                href="/register"
                className="inline-flex items-center gap-2 rounded-xl bg-white px-6 py-3 text-sm font-medium text-zinc-950 transition hover:bg-zinc-200"
              >
                Create free account
                <ArrowRight className="h-4 w-4" />
              </Link>
              <Link
                href="/docs"
                className="inline-flex items-center gap-2 rounded-xl border border-zinc-700 px-6 py-3 text-sm font-medium text-zinc-200 transition hover:bg-zinc-800"
              >
                View API docs
              </Link>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-zinc-200/70 py-8 text-center text-xs text-zinc-500 dark:border-zinc-800/70 dark:text-zinc-500">
        ContextVault — long-term memory infrastructure for AI agents.
      </footer>
    </div>
  );
}
