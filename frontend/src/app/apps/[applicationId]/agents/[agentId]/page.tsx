"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import {
  ArrowLeft,
  Bot,
  KeyRound,
  Plug,
  Settings2,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { type FormEvent, Suspense, useCallback, useEffect, useState } from "react";

import { AuthenticatedShell } from "@/components/authenticated-shell";
import { ConfirmDialog } from "@/components/confirm-dialog";
import {
  API_BASE_URL,
  ApiClientError,
  createAgentApiKey,
  deleteAgent,
  deleteAgentPermission,
  getAgent,
  listAgentApiKeys,
  listAgentPermissions,
  listNamespaces,
  revokeApiKey,
  updateAgent,
  updateApiKeyMcpMode,
  upsertAgentPermission,
} from "@/lib/api-client";
import type { Agent, AgentNamespacePermission, ApiKey, Namespace } from "@/lib/types";

interface PermissionDraft {
  can_read: boolean;
  can_write: boolean;
  can_delete: boolean;
}

export default function AgentDetailPage() {
  return (
    <Suspense
      fallback={
        <main className="mx-auto w-full max-w-5xl px-6 py-12">
          <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading agent details...</p>
        </main>
      }
    >
      <AuthenticatedShell>
        {() => <AgentDetailContent />}
      </AuthenticatedShell>
    </Suspense>
  );
}

type PendingAction =
  | { kind: "delete-agent" }
  | { kind: "revoke-permission"; namespaceId: string; namespaceName: string }
  | { kind: "revoke-key"; keyId: string; keyName: string }
  | {
      kind: "set-mcp-mode";
      keyId: string;
      keyName: string;
      mcpMode: "customer" | "developer";
    };

function AgentDetailContent() {
  const params = useParams<{ applicationId: string; agentId: string }>();
  const router = useRouter();
  const { applicationId, agentId } = params;

  const [agent, setAgent] = useState<Agent | null>(null);
  const [namespaces, setNamespaces] = useState<Namespace[]>([]);
  const [permissions, setPermissions] = useState<AgentNamespacePermission[]>([]);
  const [drafts, setDrafts] = useState<Record<string, PermissionDraft>>({});
  const [apiKeys, setApiKeys] = useState<ApiKey[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<PendingAction | null>(null);
  const [isActionBusy, setIsActionBusy] = useState(false);

  // Agent settings
  const [agentName, setAgentName] = useState("");
  const [agentDescription, setAgentDescription] = useState("");
  const [agentIsActive, setAgentIsActive] = useState(true);
  const [isSavingAgent, setIsSavingAgent] = useState(false);

  // API key issuance (raw secret held ONLY in ephemeral component memory)
  const [keyName, setKeyName] = useState("");
  const [keyExpiresAt, setKeyExpiresAt] = useState("");
  const [isIssuingKey, setIsIssuingKey] = useState(false);
  const [oneTimeRawKey, setOneTimeRawKey] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState(false);
  const [copiedSnippet, setCopiedSnippet] = useState<string | null>(null);
  const [referenceNowMs, setReferenceNowMs] = useState<number>(0);

  const syncDrafts = useCallback(
    (nsItems: Namespace[], permItems: AgentNamespacePermission[]) => {
      const permMap = new Map(permItems.map((perm) => [perm.namespace_id, perm]));
      const nextDrafts: Record<string, PermissionDraft> = {};
      for (const ns of nsItems) {
        const existing = permMap.get(ns.id);
        nextDrafts[ns.id] = {
          can_read: existing?.can_read ?? false,
          can_write: existing?.can_write ?? false,
          can_delete: existing?.can_delete ?? false,
        };
      }
      setDrafts(nextDrafts);
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      getAgent(agentId, controller.signal),
      listNamespaces(applicationId, controller.signal),
      listAgentPermissions(agentId, controller.signal),
      listAgentApiKeys(agentId, controller.signal),
    ])
      .then(([agentData, nsData, permData, keyData]) => {
        setAgent(agentData);
        setAgentName(agentData.name);
        setAgentDescription(agentData.description ?? "");
        setAgentIsActive(agentData.is_active);
        setNamespaces(nsData.items);
        setPermissions(permData.items);
        syncDrafts(nsData.items, permData.items);
        setApiKeys(keyData.items);
        setReferenceNowMs(Date.now());
        setError(null);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setError(err instanceof ApiClientError ? err.detail : "Failed to load agent details.");
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setIsLoading(false);
        }
      });
    return () => controller.abort();
  }, [agentId, applicationId, syncDrafts]);

  async function handleSaveAgent(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    setIsSavingAgent(true);
    try {
      const updated = await updateAgent(agentId, {
        name: agentName,
        description: agentDescription.trim() ? agentDescription.trim() : null,
        is_active: agentIsActive,
      });
      setAgent(updated);
      setStatusMessage("Agent updated.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to update agent.");
    } finally {
      setIsSavingAgent(false);
    }
  }

  async function handleDeleteAgent() {
    setError(null);
    try {
      await deleteAgent(agentId);
      router.push(`/apps/${applicationId}`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to delete agent.");
    }
  }

  function updateDraft(namespaceId: string, field: keyof PermissionDraft, value: boolean) {
    setDrafts((prev) => {
      const current = prev[namespaceId] ?? {
        can_read: false,
        can_write: false,
        can_delete: false,
      };
      return {
        ...prev,
        [namespaceId]: {
          ...current,
          [field]: value,
        },
      };
    });
  }

  async function handleSavePermission(event: FormEvent<HTMLFormElement>, namespaceId: string) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    const draft = drafts[namespaceId] ?? {
      can_read: false,
      can_write: false,
      can_delete: false,
    };
    try {
      const updated = await upsertAgentPermission(agentId, namespaceId, draft);
      setPermissions((prev) => {
        const filtered = prev.filter((item) => item.namespace_id !== namespaceId);
        return [...filtered, updated];
      });
      setStatusMessage("Namespace permissions saved.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to save permissions.");
    }
  }

  async function handleRevokePermission(namespaceId: string) {
    setError(null);
    setStatusMessage(null);
    try {
      await deleteAgentPermission(agentId, namespaceId);
      setPermissions((prev) => prev.filter((item) => item.namespace_id !== namespaceId));
      setDrafts((prev) => ({
        ...prev,
        [namespaceId]: { can_read: false, can_write: false, can_delete: false },
      }));
      setStatusMessage("Namespace permission revoked.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to revoke permission.");
    }
  }

  async function handleIssueKey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setStatusMessage(null);
    setCopiedKey(false);
    setIsIssuingKey(true);
    try {
      const expiresIso = keyExpiresAt ? new Date(keyExpiresAt).toISOString() : null;
      const created = await createAgentApiKey(agentId, {
        name: keyName,
        expires_at: expiresIso,
      });
      setOneTimeRawKey(created.api_key);
      const metadataOnly: ApiKey = {
        id: created.id,
        application_id: created.application_id,
        agent_id: created.agent_id,
        name: created.name,
        key_prefix: created.key_prefix,
        last_used_at: created.last_used_at,
        expires_at: created.expires_at,
        revoked_at: created.revoked_at,
        mcp_mode: created.mcp_mode,
        created_at: created.created_at,
      };
      setApiKeys((prev) => [metadataOnly, ...prev]);
      setKeyName("");
      setKeyExpiresAt("");
      setStatusMessage("API key issued. Copy the secret key now — it will never be shown again.");
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to issue API key.");
    } finally {
      setIsIssuingKey(false);
    }
  }

  async function handleRevokeKey(keyId: string) {
    setError(null);
    setStatusMessage(null);
    try {
      const revoked = await revokeApiKey(keyId);
      setApiKeys((prev) => prev.map((item) => (item.id === keyId ? revoked : item)));
      setStatusMessage(`API key "${revoked.name}" revoked.`);
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to revoke API key.");
    }
  }

  async function handleSetMcpMode(keyId: string, mcpMode: "customer" | "developer") {
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await updateApiKeyMcpMode(keyId, { mcp_mode: mcpMode });
      setApiKeys((prev) => prev.map((item) => (item.id === keyId ? updated : item)));
      setStatusMessage(
        `API key "${updated.name}" MCP mode set to ${updated.mcp_mode}.`,
      );
    } catch (err) {
      setError(err instanceof ApiClientError ? err.detail : "Unable to update MCP mode.");
    }
  }

  async function confirmPendingAction() {
    if (!pendingAction) {
      return;
    }
    setIsActionBusy(true);
    try {
      if (pendingAction.kind === "delete-agent") {
        await handleDeleteAgent();
      } else if (pendingAction.kind === "revoke-permission") {
        await handleRevokePermission(pendingAction.namespaceId);
      } else if (pendingAction.kind === "set-mcp-mode") {
        await handleSetMcpMode(pendingAction.keyId, pendingAction.mcpMode);
      } else {
        await handleRevokeKey(pendingAction.keyId);
      }
    } finally {
      setIsActionBusy(false);
      setPendingAction(null);
    }
  }

  async function handleCopyRawKey() {
    if (!oneTimeRawKey || typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    await navigator.clipboard.writeText(oneTimeRawKey);
    setCopiedKey(true);
  }

  async function handleCopySnippet(id: string, text: string) {
    if (typeof navigator === "undefined" || !navigator.clipboard) {
      return;
    }
    await navigator.clipboard.writeText(text);
    setCopiedSnippet(id);
    window.setTimeout(() => setCopiedSnippet(null), 2000);
  }

  if (isLoading) {
    return (
      <main className="mx-auto w-full max-w-5xl px-6 py-12">
        <p className="text-sm text-zinc-600 dark:text-zinc-400">Loading agent details...</p>
      </main>
    );
  }

  if (!agent) {
    return (
      <main className="mx-auto w-full max-w-3xl space-y-4 px-6 py-12">
        <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          {error ?? "Agent not found."}
        </p>
        <Link href={`/apps/${applicationId}`} className="text-sm font-medium underline">
          Back to application
        </Link>
      </main>
    );
  }

  const assignedNamespaceIds = new Set(permissions.map((perm) => perm.namespace_id));

  const dialogTitle =
    pendingAction?.kind === "delete-agent"
      ? "Delete agent"
      : pendingAction?.kind === "revoke-permission"
        ? "Revoke namespace permission"
        : pendingAction?.kind === "set-mcp-mode"
          ? "Change MCP mode"
          : "Revoke API key";

  const dialogMessage =
    pendingAction?.kind === "delete-agent"
      ? `Permanently delete agent "${agent.name}" and revoke all of its API keys? This cannot be undone.`
      : pendingAction?.kind === "revoke-permission"
        ? `Revoke all namespace permissions for "${pendingAction.namespaceName}"? The agent will immediately lose access.`
        : pendingAction?.kind === "set-mcp-mode"
          ? pendingAction.mcpMode === "developer"
            ? `Switch API key "${pendingAction.keyName}" to developer mode? Developer mode lets the key use the MCP server without a subject token and access project tools — treat it as a full-trust credential and never expose it to customer-facing apps.`
            : `Switch API key "${pendingAction.keyName}" to customer mode? MCP requests with this key will require a valid X-Subject-Token on every call, and project tools will be blocked.`
          : `Revoke API key "${pendingAction?.keyName}"? Any service using it will fail authentication immediately.`;

  const dialogConfirmLabel =
    pendingAction?.kind === "revoke-key"
      ? "Revoke key"
      : pendingAction?.kind === "set-mcp-mode"
        ? `Use ${pendingAction.mcpMode} mode`
        : "Confirm";

  const mcpUrl = `${API_BASE_URL}/mcp`;
  const mcpConfigSnippet = JSON.stringify(
    {
      mcpServers: {
        contextvault: {
          url: mcpUrl,
          headers: { Authorization: "Bearer cv_live_..." },
        },
      },
    },
    null,
    2,
  );
  const cliSnippet = [
    "# one-time setup on the agent's machine",
    "ln -sf /path/to/contextvault/cli/cv ~/.local/bin/cv",
    `cv configure --api-key cv_live_... --url ${API_BASE_URL}`,
    "cv doctor",
    "",
    "# per-repository, agents call:",
    "cv project ensure --name \"<repo>\" --ref \"$(git remote get-url origin | sed 's/\\.git$//')\"",
    "cv briefing --project \"$(git remote get-url origin)\"",
  ].join("\n");

  return (
    <main className="mx-auto w-full max-w-5xl space-y-8 px-6 py-10">
      <header className="flex flex-wrap items-start justify-between gap-4 border-b border-zinc-200 pb-6 dark:border-zinc-800">
        <div>
          <Link
            href={`/apps/${applicationId}`}
            className="inline-flex items-center gap-1 text-xs font-medium text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            Back to application
          </Link>
          <div className="mt-2 flex items-center gap-3">
            <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
              <Bot className="h-5 w-5" />
            </span>
            <div>
              <div className="flex items-center gap-3">
                <h1 className="text-2xl font-semibold tracking-tight text-zinc-950 dark:text-zinc-50">
                  {agent.name}
                </h1>
                <span
                  className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${
                    agent.is_active
                      ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
                      : "bg-zinc-200 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300"
                  }`}
                >
                  {agent.is_active ? "Active" : "Inactive"}
                </span>
              </div>
              <p className="mt-1 font-mono text-xs text-zinc-500">agent_id: {agent.id}</p>
            </div>
          </div>
        </div>
        <button
          type="button"
          onClick={() => setPendingAction({ kind: "delete-agent" })}
          className="inline-flex items-center gap-1.5 rounded-lg border border-red-300 px-3.5 py-2 text-sm font-medium text-red-700 transition hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950/40"
        >
          <Trash2 className="h-3.5 w-3.5" />
          Delete agent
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

      {/* Agent Identity Settings */}
      <section className="rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <Settings2 className="h-4.5 w-4.5" />
          </span>
          <h2 id="agent-settings-heading" className="text-lg font-semibold">
            Agent settings
          </h2>
        </div>
        <form
          onSubmit={handleSaveAgent}
          aria-labelledby="agent-settings-heading"
          className="mt-4 grid gap-4 sm:grid-cols-4"
        >
          <div>
            <label htmlFor="edit-agent-name" className="block text-sm font-medium">
              Name <span aria-hidden="true">*</span>
            </label>
            <input
              id="edit-agent-name"
              name="name"
              type="text"
              required
              value={agentName}
              onChange={(event) => setAgentName(event.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div>
            <label htmlFor="edit-agent-desc" className="block text-sm font-medium">
              Description
            </label>
            <input
              id="edit-agent-desc"
              name="description"
              type="text"
              value={agentDescription}
              onChange={(event) => setAgentDescription(event.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div className="flex items-center pt-5">
            <input
              id="edit-agent-active"
              name="is_active"
              type="checkbox"
              checked={agentIsActive}
              onChange={(event) => setAgentIsActive(event.target.checked)}
              className="h-4 w-4 rounded border-zinc-300"
            />
            <label htmlFor="edit-agent-active" className="ml-2 text-sm font-medium">
              Active (can authenticate)
            </label>
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={isSavingAgent}
              className="w-full rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {isSavingAgent ? "Saving..." : "Save changes"}
            </button>
          </div>
        </form>
      </section>

      {/* Agent Namespace Permissions */}
      <section className="space-y-4 rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <ShieldCheck className="h-4.5 w-4.5" />
          </span>
          <div>
            <h2 className="text-lg font-semibold">Namespace permissions</h2>
            <p className="text-sm text-zinc-600 dark:text-zinc-400">
              Explicit least-privilege access per namespace inside this application. Unassigned
              namespaces are denied by default.
            </p>
          </div>
        </div>

        {namespaces.length === 0 ? (
          <p className="text-sm text-zinc-500">
            Create at least one namespace in this application before assigning permissions.
          </p>
        ) : (
          <div className="space-y-3">
            {namespaces.map((ns) => {
              const draft = drafts[ns.id] ?? {
                can_read: false,
                can_write: false,
                can_delete: false,
              };
              const isAssigned = assignedNamespaceIds.has(ns.id);

              return (
                <form
                  key={ns.id}
                  onSubmit={(event) => handleSavePermission(event, ns.id)}
                  className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800"
                >
                  <div>
                    <p className="font-medium text-zinc-950 dark:text-zinc-50">{ns.name}</p>
                    <p className="font-mono text-xs text-zinc-500">{ns.slug}</p>
                  </div>

                  <fieldset className="flex flex-wrap items-center gap-5">
                    <legend className="sr-only">Permissions for {ns.name}</legend>

                    <span className="inline-flex items-center">
                      <input
                        id={`perm-read-${ns.id}`}
                        name="can_read"
                        type="checkbox"
                        checked={draft.can_read}
                        onChange={(event) => updateDraft(ns.id, "can_read", event.target.checked)}
                        className="h-4 w-4 rounded border-zinc-300"
                      />
                      <label htmlFor={`perm-read-${ns.id}`} className="ml-1.5 text-sm">
                        Read
                      </label>
                    </span>

                    <span className="inline-flex items-center">
                      <input
                        id={`perm-write-${ns.id}`}
                        name="can_write"
                        type="checkbox"
                        checked={draft.can_write}
                        onChange={(event) => updateDraft(ns.id, "can_write", event.target.checked)}
                        className="h-4 w-4 rounded border-zinc-300"
                      />
                      <label htmlFor={`perm-write-${ns.id}`} className="ml-1.5 text-sm">
                        Write
                      </label>
                    </span>

                    <span className="inline-flex items-center">
                      <input
                        id={`perm-delete-${ns.id}`}
                        name="can_delete"
                        type="checkbox"
                        checked={draft.can_delete}
                        onChange={(event) => updateDraft(ns.id, "can_delete", event.target.checked)}
                        className="h-4 w-4 rounded border-zinc-300"
                      />
                      <label htmlFor={`perm-delete-${ns.id}`} className="ml-1.5 text-sm">
                        Delete
                      </label>
                    </span>
                  </fieldset>

                  <div className="flex gap-2">
                    <button
                      type="submit"
                      className="rounded-lg bg-zinc-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-zinc-800 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
                    >
                      Save permissions
                    </button>
                    {isAssigned && (
                      <button
                        type="button"
                        onClick={() =>
                          setPendingAction({
                            kind: "revoke-permission",
                            namespaceId: ns.id,
                            namespaceName: ns.name,
                          })
                        }
                        className="rounded-lg border border-red-300 px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950/40"
                      >
                        Revoke
                      </button>
                    )}
                  </div>
                </form>
              );
            })}
          </div>
        )}
      </section>

      {/* API Keys */}
      <section className="space-y-4 rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <KeyRound className="h-4.5 w-4.5" />
          </span>
          <div>
            <h2 id="keys-heading" className="text-lg font-semibold">
              API keys ({apiKeys.length})
            </h2>
            <p className="text-sm text-zinc-600 dark:text-zinc-400">
              Machine Bearer credentials hashed server-side with HMAC-SHA256. Raw keys are
              displayed only once upon creation and never stored in the browser. MCP mode
              controls how the key authenticates to the <code>/mcp</code> endpoint: customer
              requires a subject token per request; developer is for trusted server-side agents.
            </p>
          </div>
        </div>

        {oneTimeRawKey && (
          <div
            role="status"
            aria-live="polite"
            className="space-y-3 rounded-lg border border-amber-300 bg-amber-50 p-4 text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100"
          >
            <p className="text-sm font-semibold">
              Save this API key now — you will not be able to retrieve it again.
            </p>
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-amber-200 bg-white px-3 py-2 font-mono text-xs text-zinc-950 dark:border-amber-900 dark:bg-zinc-900 dark:text-zinc-100">
              <code className="break-all">{oneTimeRawKey}</code>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={handleCopyRawKey}
                  className="rounded bg-zinc-900 px-2.5 py-1 text-xs font-medium text-white dark:bg-zinc-100 dark:text-zinc-950"
                >
                  {copiedKey ? "Copied" : "Copy"}
                </button>
                <button
                  type="button"
                  onClick={() => setOneTimeRawKey(null)}
                  className="rounded border border-zinc-300 px-2.5 py-1 text-xs font-medium dark:border-zinc-700"
                >
                  Dismiss
                </button>
              </div>
            </div>
          </div>
        )}

        <form
          onSubmit={handleIssueKey}
          aria-labelledby="keys-heading"
          className="grid gap-4 rounded-lg border border-zinc-200 p-4 sm:grid-cols-3 dark:border-zinc-800"
        >
          <div>
            <label htmlFor="key-name" className="block text-sm font-medium">
              Key name <span aria-hidden="true">*</span>
            </label>
            <input
              id="key-name"
              name="name"
              type="text"
              required
              value={keyName}
              onChange={(event) => setKeyName(event.target.value)}
              placeholder="production-worker"
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div>
            <label htmlFor="key-expires" className="block text-sm font-medium">
              Expires at (optional)
            </label>
            <input
              id="key-expires"
              name="expires_at"
              type="datetime-local"
              value={keyExpiresAt}
              onChange={(event) => setKeyExpiresAt(event.target.value)}
              className="mt-1 w-full rounded-lg border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
            />
          </div>
          <div className="flex items-end">
            <button
              type="submit"
              disabled={isIssuingKey}
              className="w-full rounded-lg bg-zinc-900 px-4 py-2 text-sm font-medium text-white hover:bg-zinc-800 disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-950 dark:hover:bg-zinc-200"
            >
              {isIssuingKey ? "Issuing..." : "Issue API key"}
            </button>
          </div>
        </form>

        {apiKeys.length === 0 ? (
          <p className="text-sm text-zinc-500">No API keys issued for this agent.</p>
        ) : (
          <ul className="divide-y divide-zinc-200 dark:divide-zinc-800">
            {apiKeys.map((apiKey) => {
              const isRevoked = apiKey.revoked_at !== null;
              const isExpired =
                !isRevoked &&
                apiKey.expires_at !== null &&
                referenceNowMs > 0 &&
                new Date(apiKey.expires_at).getTime() <= referenceNowMs;
              const statusLabel = isRevoked ? "Revoked" : isExpired ? "Expired" : "Active";

              return (
                <li
                  key={apiKey.id}
                  className="flex flex-wrap items-center justify-between gap-3 py-4"
                >
                  <div>
                    <div className="flex items-center gap-2">
                      <p className="font-medium text-zinc-950 dark:text-zinc-50">{apiKey.name}</p>
                      <span
                        className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                          statusLabel === "Active"
                            ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
                            : "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300"
                        }`}
                      >
                        {statusLabel}
                      </span>
                    </div>
                    <p className="mt-0.5 font-mono text-xs text-zinc-500">
                      prefix: {apiKey.key_prefix} &middot; last used:{" "}
                      {apiKey.last_used_at ? new Date(apiKey.last_used_at).toLocaleString() : "never"}
                      {apiKey.expires_at
                        ? ` · expires: ${new Date(apiKey.expires_at).toLocaleString()}`
                        : ""}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-3">
                    {!isRevoked && !isExpired && (
                      <label className="flex items-center gap-2 text-xs text-zinc-600 dark:text-zinc-400">
                        MCP mode
                        <select
                          value={apiKey.mcp_mode}
                          disabled={isActionBusy}
                          onChange={(event) =>
                            setPendingAction({
                              kind: "set-mcp-mode",
                              keyId: apiKey.id,
                              keyName: apiKey.name,
                              mcpMode: event.target.value as "customer" | "developer",
                            })
                          }
                          className="rounded-lg border border-zinc-300 bg-transparent px-2 py-1 text-xs dark:border-zinc-700"
                        >
                          <option value="customer">customer</option>
                          <option value="developer">developer</option>
                        </select>
                      </label>
                    )}
                    {!isRevoked && (
                      <button
                        type="button"
                        onClick={() =>
                          setPendingAction({
                            kind: "revoke-key",
                            keyId: apiKey.id,
                            keyName: apiKey.name,
                          })
                        }
                        className="rounded-lg border border-red-300 px-3 py-1.5 text-xs font-medium text-red-700 hover:bg-red-50 dark:border-red-900 dark:text-red-300 dark:hover:bg-red-950/40"
                      >
                        Revoke key
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="space-y-4 rounded-2xl border border-zinc-200 bg-white p-6 shadow-sm dark:border-zinc-800 dark:bg-zinc-950">
        <div className="flex items-center gap-3">
          <span className="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-100 text-teal-600 dark:bg-teal-950 dark:text-teal-300">
            <Plug className="h-4.5 w-4.5" />
          </span>
          <div>
            <h2 className="text-lg font-semibold">Connect an agent</h2>
            <p className="text-sm text-zinc-600 dark:text-zinc-400">
              Two ways to give an agent shared memory: MCP tools for agents that speak MCP,
              or the <code>cv</code> CLI for session hooks and agents without MCP. Both use
              this agent&apos;s API key and namespace permissions.
            </p>
          </div>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-2 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
            <h3 className="text-sm font-semibold">MCP (Streamable HTTP)</h3>
            <p className="text-xs text-zinc-500">
              Developer-mode keys need only the Bearer header. Customer-mode keys also
              require an <code>X-Subject-Token</code> per request.
            </p>
            <pre className="overflow-x-auto rounded-md bg-zinc-950 p-3 text-xs text-zinc-100">
              {mcpConfigSnippet}
            </pre>
            <button
              type="button"
              onClick={() => void handleCopySnippet("mcp", mcpConfigSnippet)}
              className="rounded bg-zinc-900 px-2.5 py-1 text-xs font-medium text-white dark:bg-zinc-100 dark:text-zinc-950"
            >
              {copiedSnippet === "mcp" ? "Copied" : "Copy config"}
            </button>
          </div>

          <div className="space-y-2 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
            <h3 className="text-sm font-semibold">cv CLI (hooks &amp; lifecycle)</h3>
            <p className="text-xs text-zinc-500">
              Stdlib-only Python script — session briefing, memory capture, and project
              continuity for Claude Code hooks, Codex AGENTS.md, and similar agents.
            </p>
            <pre className="overflow-x-auto rounded-md bg-zinc-950 p-3 text-xs text-zinc-100">
              {cliSnippet}
            </pre>
            <button
              type="button"
              onClick={() => void handleCopySnippet("cli", cliSnippet)}
              className="rounded bg-zinc-900 px-2.5 py-1 text-xs font-medium text-white dark:bg-zinc-100 dark:text-zinc-950"
            >
              {copiedSnippet === "cli" ? "Copied" : "Copy commands"}
            </button>
          </div>
        </div>

        <p className="text-xs text-zinc-500">
          Full guide, hook configs, and per-agent instructions: docs/agent-integrations.md
          in the repository.
        </p>
      </section>

      <ConfirmDialog
        open={pendingAction !== null}
        title={dialogTitle}
        message={dialogMessage}
        confirmLabel={dialogConfirmLabel}
        destructive={
          pendingAction?.kind !== "revoke-permission" &&
          !(
            pendingAction?.kind === "set-mcp-mode" &&
            pendingAction.mcpMode === "customer"
          )
        }
        isBusy={isActionBusy}
        onConfirm={() => void confirmPendingAction()}
        onCancel={() => {
          if (!isActionBusy) {
            setPendingAction(null);
          }
        }}
      />
    </main>
  );
}
