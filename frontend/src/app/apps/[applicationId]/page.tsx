"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  ArrowLeft,
  Bot,
  FolderKanban,
  KeyRound,
  Layers,
  Settings2,
  Trash2,
} from "lucide-react";
import { type FormEvent, Suspense, useEffect, useState } from "react";

import { AuthenticatedShell } from "@/components/authenticated-shell";
import { ConfirmDialog } from "@/components/confirm-dialog";
import {
  ApiClientError,
  createAgent,
  createAppProject,
  createNamespace,
  deleteAgent,
  deleteApplication,
  deleteNamespace,
  getApplication,
  listAgents,
  listAppProjects,
  listNamespaces,
  updateAgent,
  updateApplication,
  updateNamespace,
} from "@/lib/api-client";
import type { Agent, Application, Namespace, Project } from "@/lib/types";

export default function ApplicationDetailPage() {
  return (
    <Suspense
      fallback={
        <main className="mx-auto w-full max-w-5xl px-6 py-12">
          <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading application...</p>
        </main>
      }
    >
      <AuthenticatedShell>
        {() => <ApplicationDetailContent />}
      </AuthenticatedShell>
    </Suspense>
  );
}

type PendingDelete =
  | { kind: "application" }
  | { kind: "namespace"; id: string; name: string }
  | { kind: "agent"; id: string; name: string };

function ApplicationDetailContent() {
  const params = useParams<{ applicationId: string }>();
  const router = useRouter();
  const applicationId = params.applicationId;

  const [application, setApplication] = useState<Application | null>(null);
  const [namespaces, setNamespaces] = useState<Namespace[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [pendingDelete, setPendingDelete] = useState<PendingDelete | null>(null);
  const [isDeleting, setIsDeleting] = useState(false);

  // Application edit form
  const [appName, setAppName] = useState("");
  const [appSlug, setAppSlug] = useState("");
  const [isSavingApp, setIsSavingApp] = useState(false);

  // Create namespace form
  const [nsName, setNsName] = useState("");
  const [nsSlug, setNsSlug] = useState("");
  const [nsDescription, setNsDescription] = useState("");
  const [isCreatingNs, setIsCreatingNs] = useState(false);

  // Inline edit namespace state
  const [editingNsId, setEditingNsId] = useState<string | null>(null);
  const [editNsName, setEditNsName] = useState("");
  const [editNsSlug, setEditNsSlug] = useState("");
  const [editNsDescription, setEditNsDescription] = useState("");

  // Create agent form
  const [agentName, setAgentName] = useState("");
  const [agentDescription, setAgentDescription] = useState("");
  const [agentIsActive, setAgentIsActive] = useState(true);
  const [isCreatingAgent, setIsCreatingAgent] = useState(false);

  // Create project form
  const [projectName, setProjectName] = useState("");
  const [projectDescription, setProjectDescription] = useState("");
  const [isCreatingProject, setIsCreatingProject] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      getApplication(applicationId, controller.signal),
      listNamespaces(applicationId, controller.signal),
      listAgents(applicationId, controller.signal),
      listAppProjects(applicationId, controller.signal),
    ])
      .then(([appData, nsData, agentData, projectData]) => {
        setApplication(appData);
        setAppName(appData.name);
        setAppSlug(appData.slug);
        setNamespaces(nsData.items);
        setAgents(agentData.items);
        setProjects(projectData.items);
        setError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setError(err instanceof ApiClientError ? err.detail : "Failed to load application.");
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIsLoading(false);
        }
      });
    return () => controller.abort();
  }, [applicationId]);

  async function handleUpdateApp(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    setIsSavingApp(true);
    try {
      const updated = await updateApplication(applicationId, {
        name: appName,
        slug: appSlug,
      });
      setApplication(updated);
      setStatusMessage("Application updated.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to update application.");
    } finally {
      setIsSavingApp(false);
    }
  }

  async function confirmPendingDelete() {
    if (!pendingDelete) {
      return;
    }
    setError(null);
    setStatusMessage(null);
    setIsDeleting(true);
    try {
      if (pendingDelete.kind === "application") {
        await deleteApplication(applicationId);
        router.push("/apps");
        return;
      }
      if (pendingDelete.kind === "namespace") {
        await deleteNamespace(pendingDelete.id);
        setNamespaces((prev) => prev.filter((item) => item.id !== pendingDelete.id));
        setStatusMessage("Namespace deleted.");
      } else {
        await deleteAgent(pendingDelete.id);
        setAgents((prev) => prev.filter((item) => item.id !== pendingDelete.id));
        setStatusMessage("Agent deleted.");
      }
      setPendingDelete(null);
    } catch (err) {
      setError(
        err instanceof ApiClientError
          ? err.detail
          : "Unable to complete the delete operation.",
      );
      setPendingDelete(null);
    } finally {
      setIsDeleting(false);
    }
  }

  async function handleCreateNamespace(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    setIsCreatingNs(true);
    try {
      const created = await createNamespace(applicationId, {
        name: nsName,
        slug: nsSlug.trim() ? nsSlug.trim() : undefined,
        description: nsDescription.trim() ? nsDescription.trim() : null,
      });
      setNamespaces((prev) => [created, ...prev]);
      setNsName("");
      setNsSlug("");
      setNsDescription("");
      setStatusMessage(`Namespace "${created.name}" created.`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to create namespace.");
    } finally {
      setIsCreatingNs(false);
    }
  }

  function startEditingNamespace(ns: Namespace) {
    setEditingNsId(ns.id);
    setEditNsName(ns.name);
    setEditNsSlug(ns.slug);
    setEditNsDescription(ns.description ?? "");
  }

  async function handleSaveNamespace(event: FormEvent<HTMLFormElement>, namespaceId: string) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await updateNamespace(namespaceId, {
        name: editNsName,
        slug: editNsSlug,
        description: editNsDescription.trim() ? editNsDescription.trim() : null,
      });
      setNamespaces((prev) => prev.map((item) => (item.id === namespaceId ? updated : item)));
      setEditingNsId(null);
      setStatusMessage(`Namespace "${updated.name}" updated.`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to update namespace.");
    }
  }

  async function handleCreateAgent(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    setIsCreatingAgent(true);
    try {
      const created = await createAgent(applicationId, {
        name: agentName,
        description: agentDescription.trim() ? agentDescription.trim() : null,
        is_active: agentIsActive,
      });
      setAgents((prev) => [created, ...prev]);
      setAgentName("");
      setAgentDescription("");
      setAgentIsActive(true);
      setStatusMessage(`Agent "${created.name}" created.`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to create agent.");
    } finally {
      setIsCreatingAgent(false);
    }
  }

  async function handleCreateProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    setIsCreatingProject(true);
    try {
      const created = await createAppProject(applicationId, {
        name: projectName,
        description: projectDescription.trim() ? projectDescription.trim() : null,
      });
      setProjects((prev) => [created, ...prev]);
      setProjectName("");
      setProjectDescription("");
      setStatusMessage(
        `Project "${created.name}" created. Grant agents access via its "project-…" namespace.`,
      );
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to create project.");
    } finally {
      setIsCreatingProject(false);
    }
  }

  async function handleToggleAgentActive(agent: Agent) {
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await updateAgent(agent.id, { is_active: !agent.is_active });
      setAgents((prev) => prev.map((item) => (item.id === agent.id ? updated : item)));
      setStatusMessage(
        `Agent "${updated.name}" is now ${updated.is_active ? "active" : "inactive"}.`,
      );
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to update agent status.");
    }
  }

  if (isLoading) {
    return (
      <main className="mx-auto w-full max-w-5xl px-6 py-12">
        <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading application...</p>
      </main>
    );
  }

  if (!application) {
    return (
      <main className="mx-auto w-full max-w-3xl space-y-4 px-6 py-12">
        <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          {error ?? "Application not found."}
        </p>
        <Link href="/apps" className="text-sm font-medium underline">
          Back to applications
        </Link>
      </main>
    );
  }

  return (
    <main className="mx-auto w-full max-w-5xl space-y-8 px-6 py-10">
      <header className="flex flex-wrap items-start justify-between gap-4 border-b border-zinc-200 pb-6 dark:border-zinc-800">
        <div>
          <Link
            href="/apps"
            className="inline-flex items-center gap-1 text-xs font-medium text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            All applications
          </Link>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
            {application.name}
          </h1>
          <p className="mt-1 font-mono text-xs text-zinc-500">
            slug: {application.slug} &middot; id: {application.id}
          </p>
        </div>
        <button
          type="button"
          onClick={() => setPendingDelete({ kind: "application" })}
          className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 px-3.5 py-2 text-sm font-medium text-red-700 transition hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950/40"
        >
          <Trash2 className="h-3.5 w-3.5" />
          Delete application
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
      {statusMessage && (
        <p
          aria-live="polite"
          className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/40 dark:text-emerald-300"
        >
          {statusMessage}
        </p>
      )}

      {/* Application Settings */}
      <section className="rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <Settings2 className="h-4.5 w-4.5" />
          </span>
          <h2 id="app-settings-heading" className="text-lg font-semibold">
            Application settings
          </h2>
        </div>
        <form
          onSubmit={handleUpdateApp}
          aria-labelledby="app-settings-heading"
          className="mt-4 grid gap-4 sm:grid-cols-3"
        >
          <div>
            <label htmlFor="edit-app-name" className="block text-sm font-medium">
              Name <span aria-hidden="true">*</span>
            </label>
            <input
              id="edit-app-name"
              name="name"
              type="text"
              required
              value={appName}
              onChange={(event) => setAppName(event.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div>
            <label htmlFor="edit-app-slug" className="block text-sm font-medium">
              Slug <span aria-hidden="true">*</span>
            </label>
            <input
              id="edit-app-slug"
              name="slug"
              type="text"
              required
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              value={appSlug}
              onChange={(event) => setAppSlug(event.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={isSavingApp}
              className="w-full rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {isSavingApp ? "Saving..." : "Save changes"}
            </button>
          </div>
        </form>
      </section>

      {/* Namespaces Section */}
      <section className="space-y-4 rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <Layers className="h-4.5 w-4.5" />
          </span>
          <div>
            <h2 id="namespaces-heading" className="text-lg font-semibold">
              Namespaces ({namespaces.length})
            </h2>
            <p className="text-sm text-zinc-600 dark:text-zinc-400">
              Isolated memory partitions inside this application. Agents receive no access unless
              explicitly granted.
            </p>
          </div>
        </div>

        <form
          onSubmit={handleCreateNamespace}
          aria-labelledby="namespaces-heading"
          className="grid gap-4 rounded-lg border border-zinc-200 p-4 sm:grid-cols-4 dark:border-zinc-800"
        >
          <div>
            <label htmlFor="ns-name" className="block text-sm font-medium">
              Name <span aria-hidden="true">*</span>
            </label>
            <input
              id="ns-name"
              name="name"
              type="text"
              required
              value={nsName}
              onChange={(event) => setNsName(event.target.value)}
              placeholder="Support Knowledge"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div>
            <label htmlFor="ns-slug" className="block text-sm font-medium">
              Slug (optional)
            </label>
            <input
              id="ns-slug"
              name="slug"
              type="text"
              autoCorrect="off"
              autoCapitalize="none"
              spellCheck={false}
              value={nsSlug}
              onChange={(event) => setNsSlug(event.target.value)}
              placeholder="support-knowledge"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div>
            <label htmlFor="ns-desc" className="block text-sm font-medium">
              Description
            </label>
            <input
              id="ns-desc"
              name="description"
              type="text"
              value={nsDescription}
              onChange={(event) => setNsDescription(event.target.value)}
              placeholder="Optional description"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={isCreatingNs}
              className="w-full rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {isCreatingNs ? "Creating..." : "Add namespace"}
            </button>
          </div>
        </form>

        {namespaces.length === 0 ? (
          <p className="text-sm text-zinc-500">No namespaces created yet.</p>
        ) : (
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {namespaces.map((ns) => (
              <li key={ns.id} className="py-4">
                {editingNsId === ns.id ? (
                  <form
                    onSubmit={(event) => handleSaveNamespace(event, ns.id)}
                    className="grid gap-3 sm:grid-cols-4"
                  >
                    <div>
                      <label htmlFor={`edit-ns-name-${ns.id}`} className="block text-xs font-medium">
                        Name
                      </label>
                      <input
                        id={`edit-ns-name-${ns.id}`}
                        name="name"
                        type="text"
                        required
                        value={editNsName}
                        onChange={(event) => setEditNsName(event.target.value)}
                        className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-2.5 py-1.5 text-sm dark:border-zinc-700"
                      />
                    </div>
                    <div>
                      <label htmlFor={`edit-ns-slug-${ns.id}`} className="block text-xs font-medium">
                        Slug
                      </label>
                      <input
                        id={`edit-ns-slug-${ns.id}`}
                        name="slug"
                        type="text"
                        required
                        value={editNsSlug}
                        onChange={(event) => setEditNsSlug(event.target.value)}
                        className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-2.5 py-1.5 text-sm dark:border-zinc-700"
                      />
                    </div>
                    <div>
                      <label htmlFor={`edit-ns-desc-${ns.id}`} className="block text-xs font-medium">
                        Description
                      </label>
                      <input
                        id={`edit-ns-desc-${ns.id}`}
                        name="description"
                        type="text"
                        value={editNsDescription}
                        onChange={(event) => setEditNsDescription(event.target.value)}
                        className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-2.5 py-1.5 text-sm dark:border-zinc-700"
                      />
                    </div>
                    <div className="flex items-end gap-2">
                      <button
                        type="submit"
                        className="rounded-lg bg-zinc-900 px-3 py-1.5 text-xs font-medium text-white dark:bg-zinc-100 dark:text-zinc-950"
                      >
                        Save
                      </button>
                      <button
                        type="button"
                        onClick={() => setEditingNsId(null)}
                        className="rounded-lg border border-zinc-300 px-3 py-1.5 text-xs font-medium dark:border-zinc-700"
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                ) : (
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <p className="font-medium text-zinc-950 dark:text-zinc-50">{ns.name}</p>
                      <p className="font-mono text-xs text-zinc-500">
                        {ns.slug}
                        {ns.description ? ` — ${ns.description}` : ""}
                      </p>
                      <p className="mt-0.5 font-mono text-[11px] text-zinc-400">
                        id: {ns.id}
                      </p>
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => startEditingNamespace(ns)}
                        className="rounded-lg border border-zinc-300 px-3 py-1.5 text-xs font-medium hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-900"
                      >
                        Edit
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          setPendingDelete({ kind: "namespace", id: ns.id, name: ns.name })
                        }
                        className="inline-flex items-center gap-1 rounded-lg border border-red-300 px-3 py-1.5 text-xs font-medium text-red-700 transition hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950/40"
                      >
                        <Trash2 className="h-3 w-3" />
                        Delete
                      </button>
                    </div>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Projects Section */}
      <section className="space-y-4 rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <FolderKanban className="h-4.5 w-4.5" />
          </span>
          <div>
            <h2 id="projects-heading" className="text-lg font-semibold">
              Projects ({projects.length})
            </h2>
            <p className="text-sm text-zinc-600 dark:text-zinc-400">
              Shared workspaces with structured state and event history. Each project gets its
              own namespace — grant agents access to it like any other namespace.
            </p>
          </div>
        </div>

        <form
          onSubmit={handleCreateProject}
          aria-labelledby="projects-heading"
          className="grid gap-4 rounded-lg border border-zinc-200 p-4 sm:grid-cols-3 dark:border-zinc-800"
        >
          <div>
            <label htmlFor="project-name" className="block text-sm font-medium">
              Project name <span aria-hidden="true">*</span>
            </label>
            <input
              id="project-name"
              name="name"
              type="text"
              required
              value={projectName}
              onChange={(event) => setProjectName(event.target.value)}
              placeholder="Checkout Refactor"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div>
            <label htmlFor="project-desc" className="block text-sm font-medium">
              Description
            </label>
            <input
              id="project-desc"
              name="description"
              type="text"
              value={projectDescription}
              onChange={(event) => setProjectDescription(event.target.value)}
              placeholder="Optional description"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={isCreatingProject}
              className="w-full rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {isCreatingProject ? "Creating..." : "Create project"}
            </button>
          </div>
        </form>

        {projects.length === 0 ? (
          <p className="text-sm text-zinc-500">No projects yet.</p>
        ) : (
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {projects.map((project) => (
              <li
                key={project.id}
                className="flex flex-wrap items-center justify-between gap-3 py-4"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <p className="font-medium text-zinc-950 dark:text-zinc-50">
                      {project.name}
                    </p>
                    <span className="rounded-full bg-zinc-100 px-2 py-0.5 text-xs font-medium text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300">
                      {project.status}
                    </span>
                  </div>
                  {project.description && (
                    <p className="mt-0.5 text-xs text-zinc-500">{project.description}</p>
                  )}
                  <p className="mt-0.5 font-mono text-[11px] text-zinc-400">
                    id: {project.id} · namespace: {project.namespace_id} · state v
                    {project.state_version}
                  </p>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Agents Section */}
      <section className="space-y-4 rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <Bot className="h-4.5 w-4.5" />
          </span>
          <div>
            <h2 id="agents-heading" className="text-lg font-semibold">
              Agents ({agents.length})
            </h2>
            <p className="text-sm text-zinc-600 dark:text-zinc-400">
              Machine identities that authenticate via API keys and hold explicit namespace
              permissions.
            </p>
          </div>
        </div>

        <form
          onSubmit={handleCreateAgent}
          aria-labelledby="agents-heading"
          className="grid gap-4 rounded-lg border border-zinc-200 p-4 sm:grid-cols-4 dark:border-zinc-800"
        >
          <div>
            <label htmlFor="agent-name" className="block text-sm font-medium">
              Agent name <span aria-hidden="true">*</span>
            </label>
            <input
              id="agent-name"
              name="name"
              type="text"
              required
              value={agentName}
              onChange={(event) => setAgentName(event.target.value)}
              placeholder="triage-worker"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div>
            <label htmlFor="agent-desc" className="block text-sm font-medium">
              Description
            </label>
            <input
              id="agent-desc"
              name="description"
              type="text"
              value={agentDescription}
              onChange={(event) => setAgentDescription(event.target.value)}
              placeholder="Optional role description"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div className="flex items-center pt-5">
            <input
              id="agent-active"
              name="is_active"
              type="checkbox"
              checked={agentIsActive}
              onChange={(event) => setAgentIsActive(event.target.checked)}
              className="h-4 w-4 rounded border-zinc-300"
            />
            <label htmlFor="agent-active" className="ml-2 text-sm font-medium">
              Active on creation
            </label>
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={isCreatingAgent}
              className="w-full rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {isCreatingAgent ? "Creating..." : "Create agent"}
            </button>
          </div>
        </form>

        {agents.length === 0 ? (
          <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed border-zinc-300 px-6 py-8 text-center dark:border-zinc-700">
            <Bot className="h-8 w-8 text-zinc-300 dark:text-zinc-600" />
            <p className="text-sm text-zinc-500 dark:text-zinc-400">
              No agents yet. Create one above, then grant it namespace permissions and issue an
              API key.
            </p>
          </div>
        ) : (
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {agents.map((agent) => (
              <li
                key={agent.id}
                className="flex flex-wrap items-center justify-between gap-3 py-4"
              >
                <div className="flex items-center gap-3">
                  <span
                    className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ${
                      agent.is_active
                        ? "bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300"
                        : "bg-zinc-100 text-zinc-400 dark:bg-zinc-800 dark:text-zinc-500"
                    }`}
                  >
                    <Bot className="h-4.5 w-4.5" />
                  </span>
                  <div>
                    <div className="flex items-center gap-2">
                      <p className="font-medium text-zinc-950 dark:text-zinc-50">{agent.name}</p>
                      <span
                        className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                          agent.is_active
                            ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
                            : "bg-zinc-200 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"
                        }`}
                      >
                        {agent.is_active ? "Active" : "Inactive"}
                      </span>
                    </div>
                    {agent.description && (
                      <p className="mt-0.5 text-xs text-zinc-500">{agent.description}</p>
                    )}
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Link
                    href={`/apps/${applicationId}/agents/${agent.id}`}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-teal-500 dark:bg-teal-500 dark:hover:bg-teal-400"
                  >
                    <KeyRound className="h-3.5 w-3.5" />
                    Permissions &amp; API keys
                  </Link>
                  <button
                    type="button"
                    onClick={() => handleToggleAgentActive(agent)}
                    className="rounded-lg border border-zinc-300 px-3 py-1.5 text-xs font-medium hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-900"
                  >
                    {agent.is_active ? "Deactivate" : "Activate"}
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      setPendingDelete({ kind: "agent", id: agent.id, name: agent.name })
                    }
                    className="inline-flex items-center gap-1 rounded-lg border border-red-300 px-3 py-1.5 text-xs font-medium text-red-700 transition hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950/40"
                  >
                    <Trash2 className="h-3 w-3" />
                    Delete
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <ConfirmDialog
        open={pendingDelete !== null}
        title={
          pendingDelete?.kind === "application"
            ? "Delete application"
            : pendingDelete?.kind === "namespace"
              ? "Delete namespace"
              : "Delete agent"
        }
        message={
          pendingDelete?.kind === "application"
            ? `Permanently delete "${application.name}" and all of its namespaces, agents, API keys, and memories? This cannot be undone.`
            : pendingDelete?.kind === "namespace"
              ? `Permanently delete namespace "${pendingDelete.name}" and all memories inside it? This cannot be undone.`
              : `Permanently delete agent "${pendingDelete?.name}" and revoke all of its API keys? This cannot be undone.`
        }
        confirmLabel="Delete"
        destructive
        isBusy={isDeleting}
        onConfirm={() => void confirmPendingDelete()}
        onCancel={() => {
          if (!isDeleting) {
            setPendingDelete(null);
          }
        }}
      />
    </main>
  );
}
