import * as React from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  CheckCircle2,
  Copy,
  KeyRound,
  Lock,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import { ApiError, api, getErrorMessage } from '@/lib/api';
import { formatDateTime, formatRelative, shortId } from '@/lib/format';
import { extractKeyMaterial, normalizeApiKey, normalizeItems } from '@/lib/normalize';
import { canManage, highestRole } from '@/lib/permissions';
import type { ApiKey } from '@/lib/types';
import { useApiQuery } from '@/hooks/useApiQuery';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { useAuth } from '@/context/auth';
import { useProjects } from '@/context/projects';
import { useToast } from '@/components/ui/toast';
import { PageHeader } from '@/components/ui/page-header';
import { Button } from '@/components/ui/button';
import { Badge, StatusBadge } from '@/components/ui/badge';
import { Checkbox, Field, Input, Select } from '@/components/ui/input';
import {
  ConfirmDialog,
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { CopyButton } from '@/components/ui/copy-button';
import { EmptyState, ErrorState, InlineError, Spinner, TableSkeleton } from '@/components/ui/states';
import { cn } from '@/lib/cn';

interface PendingAction {
  type: 'rotate' | 'revoke';
  key: ApiKey;
}

interface RevealedKey {
  mode: 'created' | 'rotated';
  key: string;
  apiKey: ApiKey | null;
  name: string;
  scopes: string[];
  projectName: string;
}

const KNOWN_SCOPES = [
  {
    value: 'ingest',
    label: 'ingest',
    description: 'Write runs, OTLP trace spans and programmatic feedback for this project.',
  },
];

function keyDisplay(key: ApiKey): string {
  return `${key.prefix}…${key.last4}`;
}

/* --------------------------- Create key dialog --------------------------- */

function CreateKeyDialog({
  open,
  onOpenChange,
  projectId,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  onCreated: (revealed: RevealedKey) => void;
}) {
  const [name, setName] = React.useState('');
  const [scopes, setScopes] = React.useState<string[]>(['ingest']);
  const [errors, setErrors] = React.useState<{ name?: string; scopes?: string }>({});
  const [formError, setFormError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    if (open) {
      setName('');
      setScopes(['ingest']);
      setErrors({});
      setFormError(null);
      setSaving(false);
    }
  }, [open]);

  const toggleScope = (scope: string) => {
    setScopes((prev) => (prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]));
    setErrors((e) => ({ ...e, scopes: undefined }));
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const next: { name?: string; scopes?: string } = {};
    const trimmed = name.trim();
    if (!trimmed) next.name = 'Enter a name so your team can recognize this key.';
    else if (trimmed.length > 100) next.name = 'Keep the name to 100 characters or fewer.';
    if (scopes.length === 0) next.scopes = 'Select at least one scope. v0.1.1 supports the ingest scope.';
    setErrors(next);
    setFormError(null);
    if (Object.keys(next).length > 0) return;
    setSaving(true);
    try {
      const raw = await api.post<unknown>(`/projects/${encodeURIComponent(projectId)}/api-keys`, {
        name: trimmed,
        scopes,
      });
      const { apiKey, key } = extractKeyMaterial(raw);
      if (!key) {
        setFormError('The key was created, but the server did not return the full key. Rotate the key to reveal a new one.');
        setSaving(false);
        return;
      }
      onCreated({
        mode: 'created',
        key,
        apiKey,
        name: apiKey?.name ?? trimmed,
        scopes: apiKey?.scopes ?? scopes,
        projectName: '',
      });
      onOpenChange(false);
    } catch (err) {
      if (err instanceof ApiError && err.fields) {
        setErrors({ name: err.fields.name, scopes: err.fields.scopes });
      }
      setFormError(getErrorMessage(err));
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => (!saving ? onOpenChange(next) : undefined)}>
      <DialogContent size="md" data-testid="create-key-dialog">
        <DialogHeader>
          <DialogTitle>Create an API key</DialogTitle>
          <DialogDescription>
            Keys authenticate ingestion for one project. The full key is shown exactly once, right after creation — OpenSmith stores
            only a hash, prefix and last four characters.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} noValidate aria-label="Create API key form">
          <DialogBody>
            {formError && (
              <div role="alert" data-testid="create-key-error" className="rounded-xl border border-danger/35 bg-danger-soft/70 px-3.5 py-2.5 text-xs leading-relaxed text-danger">
                {formError}
              </div>
            )}
            <Field label="Key name" htmlFor="api-key-name" error={errors.name} hint="e.g. Production agent">
              <Input
                id="api-key-name"
                name="name"
                autoFocus
                placeholder="Production agent"
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  setErrors((er) => ({ ...er, name: undefined }));
                }}
                invalid={Boolean(errors.name)}
                aria-describedby={errors.name ? 'api-key-name-error' : undefined}
                disabled={saving}
                data-testid="api-key-name-input"
              />
            </Field>
            <fieldset>
              <legend className="mb-1.5 text-xs font-medium text-ink">Scopes</legend>
              <div className="space-y-2">
                {KNOWN_SCOPES.map((scope) => (
                  <label
                    key={scope.value}
                    htmlFor={`scope-${scope.value}`}
                    className={cn(
                      'flex cursor-pointer items-start gap-2.5 rounded-xl border px-3 py-2.5 transition-colors',
                      scopes.includes(scope.value) ? 'border-accent/35 bg-accent-soft/40' : 'border-line bg-surface-2/40 hover:border-line-strong',
                    )}
                  >
                    <Checkbox
                      id={`scope-${scope.value}`}
                      name="scopes"
                      value={scope.value}
                      checked={scopes.includes(scope.value)}
                      onChange={() => toggleScope(scope.value)}
                      disabled={saving}
                      className="mt-0.5"
                      data-testid={`scope-checkbox-${scope.value}`}
                    />
                    <span className="min-w-0">
                      <span className="block font-mono text-xs font-medium text-ink">{scope.label}</span>
                      <span className="mt-0.5 block text-2xs leading-relaxed text-muted">{scope.description}</span>
                    </span>
                  </label>
                ))}
              </div>
              {errors.scopes && (
                <p role="alert" className="mt-1.5 text-xs text-danger">
                  {errors.scopes}
                </p>
              )}
              <p className="mt-2 flex items-start gap-1.5 text-2xs leading-relaxed text-faint">
                <ShieldAlert aria-hidden="true" className="mt-px h-3 w-3 shrink-0" />
                v0.1.1 defines only the <code className="font-mono">ingest</code> scope. API keys cannot access web admin endpoints or
                read traces.
              </p>
            </fieldset>
          </DialogBody>
          <DialogFooter>
            <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={saving} data-testid="create-key-cancel">
              Cancel
            </Button>
            <Button
              type="submit"
              variant="primary"
              loading={saving}
              icon={!saving ? <KeyRound aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              data-testid="create-key-submit"
            >
              {saving ? 'Creating key…' : 'Create key'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/* --------------------------- One-time reveal ---------------------------- */

function RevealDialog({
  revealed,
  onDone,
}: {
  revealed: RevealedKey | null;
  onDone: () => void;
}) {
  return (
    <Dialog
      open={revealed !== null}
      onOpenChange={(open) => {
        if (!open) onDone();
      }}
    >
      <DialogContent
        size="lg"
        hideClose
        data-testid="reveal-key-dialog"
        onEscapeKeyDown={(event) => event.preventDefault()}
        onPointerDownOutside={(event) => event.preventDefault()}
        onInteractOutside={(event) => event.preventDefault()}
      >
        <DialogHeader>
          <div className="flex items-start gap-3">
            <span className="mt-0.5 inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-accent/30 bg-accent-soft text-accent">
              <KeyRound aria-hidden="true" className="h-5 w-5" />
            </span>
            <div className="min-w-0">
              <DialogTitle data-testid="reveal-title">
                {revealed?.mode === 'rotated' ? 'API key rotated — copy your new key' : 'API key created — copy it now'}
              </DialogTitle>
              <DialogDescription>
                {revealed?.mode === 'rotated'
                  ? `The previous key${revealed?.apiKey?.rotated_from_id ? ` (${shortId(revealed.apiKey.rotated_from_id, 8, 4)})` : ''} was revoked. This replacement is shown once.`
                  : 'This is the only time the full key will be displayed. Store it in your secret manager before continuing.'}
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>
        <DialogBody>
          {revealed && (
            <>
              <div
                className="flex items-start gap-2.5 rounded-xl border border-warning/35 bg-warning-soft/60 px-3.5 py-3 text-xs leading-relaxed text-warning"
                role="note"
                data-testid="reveal-warning"
              >
                <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
                <span>
                  <span className="font-semibold">You will not see this key again.</span> OpenSmith stores only a SHA-256 hash plus the
                  prefix and last four characters. If you lose it, revoke it and create or rotate a new key. Never commit it or paste
                  it into logs.
                </span>
              </div>

              <div className="overflow-hidden rounded-xl border border-accent/35 bg-surface-2/60">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-2/80 px-3 py-2">
                  <span className="mono-label flex items-center gap-1.5">
                    <Lock aria-hidden="true" className="h-3 w-3" />
                    Full API key — one-time reveal
                  </span>
                  <CopyButton
                    value={revealed.key}
                    label="API key"
                    showLabel
                    testId="reveal-copy-button"
                    className="h-7 rounded-md border border-accent/30 bg-accent-soft px-2.5 text-2xs font-medium text-accent hover:border-accent/50 hover:bg-accent/20 hover:text-accent"
                  />
                </div>
                <code
                  className="block break-all px-4 py-4 font-mono text-[13px] leading-relaxed tracking-tight text-ink select-all"
                  data-testid="revealed-key"
                  aria-label="Full API key"
                >
                  {revealed.key}
                </code>
              </div>

              <dl className="grid gap-x-4 gap-y-3 rounded-xl border border-line bg-surface-2/40 p-4 text-xs sm:grid-cols-2">
                <div>
                  <dt className="mono-label mb-1">Name</dt>
                  <dd className="break-words text-ink/90">{revealed.apiKey?.name ?? revealed.name}</dd>
                </div>
                <div>
                  <dt className="mono-label mb-1">Prefix / last 4</dt>
                  <dd className="font-mono text-[11px] text-ink/90">
                    {revealed.apiKey ? keyDisplay(revealed.apiKey) : '—'}
                  </dd>
                </div>
                <div>
                  <dt className="mono-label mb-1">Scopes</dt>
                  <dd className="flex flex-wrap gap-1">
                    {(revealed.apiKey?.scopes ?? revealed.scopes).map((scope) => (
                      <Badge key={scope} tone="accent" className="font-mono">
                        {scope}
                      </Badge>
                    ))}
                  </dd>
                </div>
                <div>
                  <dt className="mono-label mb-1">Project</dt>
                  <dd className="text-ink/90">{revealed.projectName || 'Selected project'}</dd>
                </div>
              </dl>

              <div className="rounded-xl border border-line bg-surface-2/40 p-3.5">
                <p className="eyebrow mb-2">Send it on ingestion requests</p>
                <pre className="code-scroll overflow-x-auto rounded-lg border border-line bg-canvas/70 px-3 py-2.5 font-mono text-[11px] leading-relaxed text-muted">
                  {'Authorization: Bearer '}
                  <span className="text-accent">osm_live_…</span>
                  {'\nX-API-Key: '}
                  <span className="text-accent">osm_live_…</span>
                </pre>
                <p className="mt-2 text-2xs leading-relaxed text-faint">
                  Either header works. Keys are project-scoped and are not accepted for web administrator endpoints.
                </p>
              </div>
            </>
          )}
        </DialogBody>
        <DialogFooter>
          <Button
            type="button"
            variant="primary"
            onClick={onDone}
            icon={<CheckCircle2 aria-hidden="true" className="h-4 w-4" />}
            data-testid="reveal-done"
          >
            I&apos;ve stored the key safely — hide it
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/* ---------------------------------- Page --------------------------------- */

export default function ApiKeysPage() {
  useDocumentTitle('API Keys');
  const [searchParams, setSearchParams] = useSearchParams();
  const { projects } = useProjects();
  const { memberships } = useAuth();
  const { toast } = useToast();
  const role = highestRole(memberships);
  const canManageKeys = canManage(memberships);
  const projectParam = searchParams.get('project') ?? '';

  const [projectId, setProjectId] = React.useState<string>(() => {
    if (projectParam && projects.some((p) => p.id === projectParam)) return projectParam;
    return projects[0]?.id ?? '';
  });

  React.useEffect(() => {
    const candidate =
      projectParam && projects.some((p) => p.id === projectParam)
        ? projectParam
        : projects.find((p) => p.id === projectId)?.id ?? projects[0]?.id ?? '';
    if (!candidate) return;
    if (!projects.some((p) => p.id === projectId) || (projectParam && projectParam !== projectId)) {
      setProjectId(candidate);
    }
  }, [projectParam, projects, projectId]);

  const project = projects.find((p) => p.id === projectId) ?? null;

  const selectProject = (id: string) => {
    setProjectId(id);
    const next = new URLSearchParams(searchParams);
    if (id) next.set('project', id);
    else next.delete('project');
    setSearchParams(next, { replace: true });
  };

  const query = useApiQuery(canManageKeys && projectId ? `keys:${projectId}` : null, (signal) =>
    api
      .get<unknown>(`/projects/${encodeURIComponent(projectId)}/api-keys`, { signal })
      .then((raw) => normalizeItems(raw, 'items', normalizeApiKey)),
  );
  const keys = query.data ?? [];

  const [createOpen, setCreateOpen] = React.useState(false);
  const [pending, setPending] = React.useState<PendingAction | null>(null);
  const [actionBusy, setActionBusy] = React.useState(false);
  const [actionError, setActionError] = React.useState<string | null>(null);
  const [revealed, setRevealed] = React.useState<RevealedKey | null>(null);

  const openCreate = () => {
    setCreateOpen(true);
  };

  const handleCreated = (next: RevealedKey) => {
    setRevealed({ ...next, projectName: project?.name ?? '' });
    query.reload();
  };

  const requestAction = (action: PendingAction) => {
    setActionError(null);
    setPending(action);
  };

  const performAction = async () => {
    if (!pending || actionBusy || !projectId) return;
    setActionBusy(true);
    setActionError(null);
    const { type, key } = pending;
    try {
      if (type === 'revoke') {
        await api.delete(`/projects/${encodeURIComponent(projectId)}/api-keys/${encodeURIComponent(key.id)}`);
        setPending(null);
        toast({
          title: 'API key revoked',
          description: `“${key.name}” can no longer authenticate. Requests using it now fail with 401 invalid_api_key.`,
          variant: 'success',
        });
        query.reload();
      } else {
        const raw = await api.post<unknown>(
          `/projects/${encodeURIComponent(projectId)}/api-keys/${encodeURIComponent(key.id)}/rotate`,
          {},
        );
        const material = extractKeyMaterial(raw);
        setPending(null);
        if (!material.key) {
          toast({
            title: 'Key rotated, but the new key was not returned',
            description: 'Rotate the replacement key again to reveal a full key exactly once.',
            variant: 'warning',
          });
          query.reload();
        } else {
          setRevealed({
            mode: 'rotated',
            key: material.key,
            apiKey: material.apiKey,
            name: material.apiKey?.name ?? key.name,
            scopes: material.apiKey?.scopes ?? key.scopes,
            projectName: project?.name ?? '',
          });
          query.reload();
        }
      }
    } catch (err) {
      setActionError(getErrorMessage(err));
    } finally {
      setActionBusy(false);
    }
  };

  const dismissReveal = () => {
    setRevealed(null);
    toast({
      title: 'Full key hidden',
      description: 'It will not be shown again. Only the prefix and last four characters remain visible.',
      variant: 'info',
    });
  };

  const activeCount = keys.filter((k) => k.status === 'active').length;

  return (
    <div>
      <PageHeader
        title="API Keys"
        description="Project-scoped keys authenticate run ingestion, OTLP spans and programmatic feedback. Full keys are revealed exactly once — only the prefix and last four characters are stored for display."
        actions={
          <>
            <Button
              variant="secondary"
              onClick={query.reload}
              loading={query.loading && Boolean(query.data)}
              icon={!(query.loading && query.data) ? <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              aria-label="Refresh API keys"
              disabled={!canManageKeys || !projectId}
              data-testid="keys-refresh"
            >
              <span className="hidden sm:inline">Refresh</span>
            </Button>
            <Button
              variant="primary"
              onClick={openCreate}
              disabled={!canManageKeys || !projectId}
              icon={<Plus aria-hidden="true" className="h-4 w-4" />}
              title={!canManageKeys ? 'Requires an owner or admin role' : undefined}
              data-testid="new-api-key-button"
            >
              Create API key
            </Button>
          </>
        }
      />

      {/* Project selector */}
      <div className="panel mb-4 flex flex-col gap-3 p-3 sm:flex-row sm:items-center sm:justify-between sm:p-4">
        <label className="flex w-full flex-col gap-1.5 text-2xs text-muted sm:w-auto sm:flex-row sm:items-center sm:gap-2.5">
          <span className="font-medium uppercase tracking-[0.08em] text-faint">Project</span>
          <Select
            aria-label="API keys project"
            value={projectId}
            onChange={(e) => selectProject(e.target.value)}
            disabled={projects.length === 0}
            className="h-9 min-w-[220px] text-xs sm:w-[260px]"
            data-testid="keys-project-select"
          >
            {projects.length === 0 && <option value="">No projects available</option>}
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
                {p.status === 'archived' ? ' (archived)' : ''}
              </option>
            ))}
          </Select>
        </label>
        {project && (
          <div className="flex flex-wrap items-center gap-2 text-2xs text-faint">
            <StatusBadge status={project.status} />
            <span className="font-mono">{project.slug || shortId(project.id, 8, 4)}</span>
            {query.data && (
              <>
                <span aria-hidden="true">·</span>
                <span data-testid="keys-count">
                  {activeCount} active / {keys.length} total
                </span>
              </>
            )}
          </div>
        )}
      </div>

      {project?.status === 'archived' && (
        <div className="mb-4 flex items-start gap-2.5 rounded-xl border border-warning/30 bg-warning-soft/50 px-3.5 py-3 text-xs leading-relaxed text-warning" role="note">
          <AlertTriangle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
          <span>
            “{project.name}” is archived. Existing keys still identify the project, but ingestion, OTLP and programmatic feedback
            writes are rejected with <code className="font-mono text-[11px]">409 project_archived</code> until the project is
            reactivated on the Projects page.
          </span>
        </div>
      )}

      {!canManageKeys && (
        <div className="panel mb-4 p-4 sm:p-5" data-testid="keys-role-denied">
          <EmptyState
            icon={Lock}
            title="API keys are restricted to owners and admins"
            description={`You are signed in with the ${role === 'member' ? 'Member' : role} role in ${memberships[0]?.organization_name ?? 'your organization'}. Members can read projects, traces and threads, but API key metadata, creation, rotation and revocation require an organization owner or admin.`}
            action={
              <Button asChild variant="secondary" size="sm">
                <Link to="/projects">View projects</Link>
              </Button>
            }
            testId="keys-role-empty"
          />
        </div>
      )}

      {canManageKeys && projects.length === 0 && (
        <div className="panel p-4 sm:p-5">
          <EmptyState
            icon={KeyRound}
            title="No project to attach a key to"
            description="API keys belong to a project. Create a project first, then return here to generate a key for ingestion."
            action={
              <Button asChild variant="primary" size="sm">
                <Link to="/projects">Go to Projects</Link>
              </Button>
            }
            testId="keys-no-projects"
          />
        </div>
      )}

      {canManageKeys && projectId && (
        <section className="panel overflow-hidden" aria-label="API keys" data-testid="keys-panel">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3 sm:px-5">
            <div>
              <h2 className="text-sm font-semibold text-ink">Keys in {project?.name ?? 'this project'}</h2>
              <p className="mt-0.5 text-xs text-muted">Newest first · revoked keys are kept for audit context</p>
            </div>
            {query.loading && query.data && (
              <span className="inline-flex items-center gap-1.5 text-2xs text-faint" role="status">
                <Spinner className="h-3 w-3" /> Updating…
              </span>
            )}
          </div>

          {query.error && query.data && (
            <div className="px-4 pt-3 sm:px-5">
              <InlineError message={`Could not refresh API keys: ${getErrorMessage(query.error)}`} onRetry={query.reload} />
            </div>
          )}

          {query.initialLoading && <TableSkeleton rows={4} cols={6} />}

          {query.error && !query.data && (
            <div className="p-4 sm:p-5">
              <ErrorState
                title={query.error instanceof ApiError && query.error.status === 403 ? 'You do not have access to API keys' : 'Could not load API keys'}
                message={getErrorMessage(query.error)}
                onRetry={query.reload}
                testId="keys-error"
              />
            </div>
          )}

          {query.data && keys.length === 0 && (
            <div className="p-4 sm:p-5">
              <EmptyState
                icon={KeyRound}
                title="No API keys yet"
                description={`Create a project-scoped key to start sending runs, OTLP spans or programmatic feedback to ${project?.name ?? 'this project'}. The full key is shown once at creation.`}
                action={
                  <Button variant="primary" size="sm" onClick={openCreate} icon={<Plus aria-hidden="true" className="h-3.5 w-3.5" />}>
                    Create API key
                  </Button>
                }
                testId="keys-empty"
              />
            </div>
          )}

          {query.data && keys.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[820px] text-left" aria-label="API keys">
                <thead>
                  <tr className="border-b border-line bg-surface-2/40 text-2xs uppercase tracking-[0.08em] text-faint">
                    <th scope="col" className="px-4 py-2.5 font-medium sm:px-5">Name</th>
                    <th scope="col" className="px-3 py-2.5 font-medium">Key</th>
                    <th scope="col" className="px-3 py-2.5 font-medium">Status</th>
                    <th scope="col" className="px-3 py-2.5 font-medium">Scopes</th>
                    <th scope="col" className="px-3 py-2.5 font-medium">Created</th>
                    <th scope="col" className="px-3 py-2.5 font-medium">Last used</th>
                    <th scope="col" className="px-3 py-2.5 pr-5 text-right font-medium sm:pr-5">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {keys.map((key) => {
                    const active = key.status === 'active';
                    return (
                      <tr
                        key={key.id}
                        data-testid="api-key-row"
                        data-key-id={key.id}
                        data-key-status={key.status}
                        className={cn('transition-colors hover:bg-surface-2/40', !active && 'opacity-70')}
                      >
                        <td className="px-4 py-3 sm:px-5">
                          <div className="flex items-start gap-2.5">
                            <span
                              className={cn(
                                'mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border',
                                active ? 'border-accent/25 bg-accent-soft text-accent' : 'border-line bg-surface-2 text-faint',
                              )}
                            >
                              <KeyRound aria-hidden="true" className="h-3.5 w-3.5" />
                            </span>
                            <div className="min-w-0">
                              <p className="max-w-[220px] truncate text-[13px] font-medium text-ink" title={key.name} data-testid="api-key-name">
                                {key.name}
                              </p>
                              <p className="mt-0.5 font-mono text-[10px] text-faint" title={`Key ID: ${key.id}`}>
                                {shortId(key.id, 8, 4)}
                              </p>
                              {key.rotated_from_id && (
                                <p className="mt-0.5 text-[10px] text-faint" title={`Replaces key ${key.rotated_from_id}`}>
                                  rotated from <span className="font-mono">{shortId(key.rotated_from_id, 8, 4)}</span>
                                </p>
                              )}
                            </div>
                          </div>
                        </td>
                        <td className="px-3 py-3">
                          <span
                            className="inline-flex items-center rounded-md border border-line bg-surface-2 px-2 py-1 font-mono text-[11px] text-ink/90"
                            title="Only the prefix and last four characters are stored for display. The full key is never shown again."
                            data-testid="api-key-masked"
                          >
                            {keyDisplay(key)}
                          </span>
                        </td>
                        <td className="px-3 py-3">
                          <StatusBadge status={key.status} />
                        </td>
                        <td className="px-3 py-3">
                          <div className="flex flex-wrap gap-1">
                            {key.scopes.length === 0 ? (
                              <span className="text-xs text-faint">—</span>
                            ) : (
                              key.scopes.map((scope) => (
                                <span key={scope} className="rounded border border-line bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-muted">
                                  {scope}
                                </span>
                              ))
                            )}
                          </div>
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-xs text-muted" title={formatDateTime(key.created_at)}>
                          {formatRelative(key.created_at)}
                        </td>
                        <td className="whitespace-nowrap px-3 py-3 text-xs text-muted" title={key.last_used_at ? formatDateTime(key.last_used_at) : undefined}>
                          {key.last_used_at ? formatRelative(key.last_used_at) : <span className="text-faint">Never</span>}
                        </td>
                        <td className="px-3 py-3 pr-4 text-right sm:pr-5">
                          {active ? (
                            <div className="flex items-center justify-end gap-1.5">
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => requestAction({ type: 'rotate', key })}
                                icon={<RotateCcw aria-hidden="true" className="h-3.5 w-3.5" />}
                                aria-label={`Rotate API key ${key.name}`}
                                data-testid="api-key-rotate"
                              >
                                Rotate
                              </Button>
                              <Button
                                variant="ghost"
                                size="sm"
                                className="text-danger hover:bg-danger-soft hover:text-danger"
                                onClick={() => requestAction({ type: 'revoke', key })}
                                icon={<Trash2 aria-hidden="true" className="h-3.5 w-3.5" />}
                                aria-label={`Revoke API key ${key.name}`}
                                data-testid="api-key-revoke"
                              >
                                Revoke
                              </Button>
                            </div>
                          ) : (
                            <span className="text-2xs text-faint" title={key.revoked_at ? formatDateTime(key.revoked_at) : undefined}>
                              {key.revoked_at ? `Revoked ${formatRelative(key.revoked_at)}` : 'Revoked'}
                            </span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* Usage guidance */}
      {canManageKeys && projectId && (
        <section className="panel mt-4 p-4 sm:p-5" aria-label="Using API keys" data-testid="keys-usage-info">
          <div className="grid gap-4 lg:grid-cols-2">
            <div>
              <h2 className="flex items-center gap-2 text-sm font-semibold text-ink">
                <Copy aria-hidden="true" className="h-3.5 w-3.5 text-accent" />
                How to authenticate ingestion
              </h2>
              <p className="mt-1.5 text-xs leading-relaxed text-muted">
                Send a key as a bearer token or <code className="font-mono text-[11px]">X-API-Key</code> on ingestion, OTLP and feedback
                write requests. Keys are scoped to <span className="font-medium text-ink">{project?.name ?? 'this project'}</span> and
                never act as web administrator credentials.
              </p>
              <pre className="code-scroll mt-3 overflow-x-auto rounded-xl border border-line bg-canvas/60 px-3.5 py-3 font-mono text-[11px] leading-relaxed text-muted">
                {'curl -X POST "$BASE/api/v1/runs" \\\n  -H "Authorization: Bearer '}
                <span className="text-accent">osm_live_…</span>
                {'" \\\n  -H "Content-Type: application/json" \\\n  -d \'{"name":"agent.run","run_type":"agent"}\''}
              </pre>
            </div>
            <div className="space-y-2.5 rounded-xl border border-line bg-surface-2/40 p-4">
              <p className="eyebrow">Key hygiene</p>
              {[
                'Full keys are shown once, at creation or rotation. Dismissing the reveal clears the key from the console.',
                'Rotating immediately revokes the old key and issues a replacement with the same scopes — update your deployments promptly.',
                'Revoked keys fail with 401 invalid_api_key. A key cannot be un-revoked; create a new one instead.',
                'Only the prefix and last four characters are ever displayed afterwards. OpenSmith stores a SHA-256 hash — never the full key.',
                'API keys are never written to browser storage, URLs, analytics, or console logs by this UI.',
              ].map((line) => (
                <p key={line} className="flex items-start gap-2 text-2xs leading-relaxed text-muted">
                  <ShieldAlert aria-hidden="true" className="mt-0.5 h-3 w-3 shrink-0 text-faint" />
                  <span>{line}</span>
                </p>
              ))}
            </div>
          </div>
        </section>
      )}

      <CreateKeyDialog open={createOpen} onOpenChange={setCreateOpen} projectId={projectId} onCreated={handleCreated} />

      <RevealDialog revealed={revealed} onDone={dismissReveal} />

      <ConfirmDialog
        open={pending !== null}
        onOpenChange={(open) => {
          if (!open && !actionBusy) {
            setPending(null);
            setActionError(null);
          }
        }}
        title={
          pending?.type === 'rotate'
            ? `Rotate “${pending.key.name}”?`
            : `Revoke “${pending?.key.name ?? ''}”?`
        }
        description={
          pending?.type === 'rotate'
            ? 'Rotating immediately revokes this key and issues a replacement with the same scopes. Requests using the old key will start failing with 401. The new full key is shown exactly once after rotation.'
            : 'Revoking takes effect immediately: requests using this key will fail with 401 invalid_api_key. This cannot be undone — you would need to create or rotate a new key. Existing traces and feedback are unaffected.'
        }
        confirmLabel={pending?.type === 'rotate' ? 'Rotate key' : 'Revoke key'}
        onConfirm={performAction}
        destructive={pending?.type === 'revoke'}
        loading={actionBusy}
        confirmTestId={pending?.type === 'rotate' ? 'rotate-key-confirm' : 'revoke-key-confirm'}
      >
        <div className="rounded-lg border border-line bg-surface-2/50 px-3 py-2.5 text-xs">
          <p className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-ink">{pending?.key.name}</span>
            <span className="font-mono text-[11px] text-faint">{pending ? keyDisplay(pending.key) : ''}</span>
          </p>
          {pending && pending.key.last_used_at && (
            <p className="mt-1 text-2xs text-faint">
              Last used {formatRelative(pending.key.last_used_at)} · created {formatRelative(pending.key.created_at)}
            </p>
          )}
          {pending && !pending.key.last_used_at && (
            <p className="mt-1 text-2xs text-faint">This key has never been used · created {formatRelative(pending.key.created_at)}</p>
          )}
        </div>
        {actionError && (
          <div role="alert" data-testid="key-action-error" className="rounded-lg border border-danger/35 bg-danger-soft/70 px-3 py-2.5 text-xs leading-relaxed text-danger">
            {actionError}
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}
