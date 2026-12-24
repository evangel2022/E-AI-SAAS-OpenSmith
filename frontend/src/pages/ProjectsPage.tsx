import * as React from 'react';
import { Link } from 'react-router-dom';
import {
  Archive,
  ArchiveRestore,
  ArrowRight,
  Clock3,
  FolderKanban,
  KeyRound,
  Lock,
  Pencil,
  Plus,
  RefreshCw,
  ShieldCheck,
  Waypoints,
} from 'lucide-react';
import { ApiError, api, getErrorMessage } from '@/lib/api';
import { formatDateTime, formatRelative, shortId } from '@/lib/format';
import { normalizeProjectCreate } from '@/lib/normalize';
import { canManage, highestRole } from '@/lib/permissions';
import { tracesPathForProject } from '@/lib/links';
import type { Project } from '@/lib/types';
import { useAuth } from '@/context/auth';
import { useProjects } from '@/context/projects';
import { useToast } from '@/components/ui/toast';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { PageHeader } from '@/components/ui/page-header';
import { Button } from '@/components/ui/button';
import { StatusBadge } from '@/components/ui/badge';
import { Field, Input, Select, Textarea } from '@/components/ui/input';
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
import { EmptyState, ErrorState, InlineError, Skeleton } from '@/components/ui/states';
import { cn } from '@/lib/cn';

const RETENTION_MIN = 1;
const RETENTION_MAX = 3650;

function retentionLabel(days: number | null): string {
  return days === null ? 'Keep forever' : `${days} day${days === 1 ? '' : 's'}`;
}

interface ProjectFormValues {
  name: string;
  description: string;
  status: 'active' | 'archived';
  retention: string;
}

function toFormValues(project: Project | null): ProjectFormValues {
  return {
    name: project?.name ?? '',
    description: project?.description ?? '',
    status: project?.status ?? 'active',
    retention: project?.retention_days === null || project?.retention_days === undefined ? '' : String(project.retention_days),
  };
}

type ProjectFormErrors = Partial<Record<'name' | 'description' | 'retention' | 'status', string>>;

function validateProjectForm(values: ProjectFormValues): ProjectFormErrors {
  const errors: ProjectFormErrors = {};
  const name = values.name.trim();
  if (!name) errors.name = 'Enter a project name.';
  else if (name.length > 120) errors.name = 'Keep the name to 120 characters or fewer.';
  if (values.description.length > 1000) errors.description = 'Keep the description to 1,000 characters or fewer.';
  if (values.retention.trim() !== '') {
    const parsed = Number(values.retention);
    if (!Number.isInteger(parsed) || parsed < RETENTION_MIN || parsed > RETENTION_MAX) {
      errors.retention = `Enter a whole number from ${RETENTION_MIN} to ${RETENTION_MAX}, or leave empty to keep data forever.`;
    }
  }
  return errors;
}

function ProjectFormDialog({
  open,
  onOpenChange,
  project,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  project: Project | null;
  onSaved: (project: Project, mode: 'create' | 'edit') => void;
}) {
  const isEdit = project !== null;
  const { toast } = useToast();
  const [values, setValues] = React.useState<ProjectFormValues>(() => toFormValues(project));
  const [errors, setErrors] = React.useState<ProjectFormErrors>({});
  const [formError, setFormError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [touched, setTouched] = React.useState(false);

  React.useEffect(() => {
    if (open) {
      setValues(toFormValues(project));
      setErrors({});
      setFormError(null);
      setSaving(false);
      setTouched(false);
    }
  }, [open, project]);

  const update = (patch: Partial<ProjectFormValues>) => {
    setValues((v) => ({ ...v, ...patch }));
    if (touched) {
      setErrors(validateProjectForm({ ...values, ...patch }));
    }
    setFormError(null);
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setTouched(true);
    const nextErrors = validateProjectForm(values);
    setErrors(nextErrors);
    setFormError(null);
    if (Object.keys(nextErrors).length > 0) return;
    const retention = values.retention.trim() === '' ? null : Number(values.retention);
    setSaving(true);
    try {
      let saved: Project;
      if (isEdit && project) {
        const raw = await api.patch<unknown>(`/projects/${encodeURIComponent(project.id)}`, {
          name: values.name.trim(),
          description: values.description.trim(),
          status: values.status,
          retention_days: retention,
        });
        saved = normalizeProjectCreate(raw);
        toast({
          title: 'Project updated',
          description:
            values.status === 'archived'
              ? `“${saved.name || values.name.trim()}” is archived. Reads remain available; ingestion is paused.`
              : `Changes to “${saved.name || values.name.trim()}” are saved.`,
          variant: 'success',
        });
      } else {
        const raw = await api.post<unknown>('/projects', {
          name: values.name.trim(),
          description: values.description.trim(),
          retention_days: retention,
        });
        saved = normalizeProjectCreate(raw);
        toast({
          title: 'Project created',
          description: `“${saved.name || values.name.trim()}” is ready. Create an API key to start ingesting runs.`,
          variant: 'success',
        });
      }
      onSaved(saved, isEdit ? 'edit' : 'create');
      onOpenChange(false);
    } catch (err) {
      if (err instanceof ApiError && err.fields) {
        setErrors({
          name: err.fields.name,
          description: err.fields.description,
          retention: err.fields.retention_days ?? err.fields.retention,
          status: err.fields.status,
        });
      }
      setFormError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => (!saving ? onOpenChange(next) : undefined)}>
      <DialogContent size="md" data-testid="project-form-dialog">
        <DialogHeader>
          <DialogTitle>{isEdit ? 'Edit project' : 'Create a project'}</DialogTitle>
          <DialogDescription>
            {isEdit
              ? 'Update the project name, description, lifecycle status and retention window. Project data stays isolated by project_id.'
              : 'Projects isolate traces, runs, threads, feedback and API keys. A default workspace is used automatically; a URL-safe slug is generated from the name.'}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} noValidate aria-label={isEdit ? 'Edit project form' : 'Create project form'}>
          <DialogBody>
            {formError && (
              <div role="alert" data-testid="project-form-error" className="rounded-xl border border-danger/35 bg-danger-soft/70 px-3.5 py-2.5 text-xs leading-relaxed text-danger">
                {formError}
              </div>
            )}
            <Field label="Project name" htmlFor="project-name" error={errors.name}>
              <Input
                id="project-name"
                name="name"
                autoFocus
                placeholder="e.g. Support Copilot"
                value={values.name}
                onChange={(e) => update({ name: e.target.value })}
                invalid={Boolean(errors.name)}
                aria-describedby={errors.name ? 'project-name-error' : undefined}
                disabled={saving}
                data-testid="project-name-input"
              />
            </Field>
            <Field label="Description" htmlFor="project-description" optional error={errors.description} hint={`${values.description.length}/1000`}>
              <Textarea
                id="project-description"
                name="description"
                rows={3}
                placeholder="What does this project trace? e.g. Production support agent"
                value={values.description}
                onChange={(e) => update({ description: e.target.value })}
                invalid={Boolean(errors.description)}
                aria-describedby={errors.description ? 'project-description-error' : undefined}
                disabled={saving}
                data-testid="project-description-input"
              />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              {isEdit && (
                <Field label="Status" htmlFor="project-status" error={errors.status}>
                  <Select
                    id="project-status"
                    name="status"
                    value={values.status}
                    onChange={(e) => update({ status: e.target.value === 'archived' ? 'archived' : 'active' })}
                    invalid={Boolean(errors.status)}
                    disabled={saving}
                    data-testid="project-status-input"
                  >
                    <option value="active">Active — reads and ingestion</option>
                    <option value="archived">Archived — reads only, ingestion paused</option>
                  </Select>
                </Field>
              )}
              <Field
                label="Retention (days)"
                htmlFor="project-retention"
                optional
                error={errors.retention}
                hint="Leave empty to keep forever"
                className={isEdit ? '' : 'sm:col-span-2'}
              >
                <Input
                  id="project-retention"
                  name="retention_days"
                  type="number"
                  min={RETENTION_MIN}
                  max={RETENTION_MAX}
                  step={1}
                  inputMode="numeric"
                  placeholder="Keep forever"
                  value={values.retention}
                  onChange={(e) => update({ retention: e.target.value })}
                  invalid={Boolean(errors.retention)}
                  aria-describedby={errors.retention ? 'project-retention-error' : undefined}
                  disabled={saving}
                  data-testid="project-retention-input"
                />
              </Field>
            </div>
            <div className="flex items-start gap-2 rounded-xl border border-line bg-surface-2/40 px-3.5 py-2.5">
              <ShieldCheck aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" />
              <p className="text-2xs leading-relaxed text-muted">
                <span className="font-medium text-ink">Isolation:</span> traces, runs, threads, feedback and API keys are scoped to
                this project&apos;s <code className="font-mono text-[10px]">project_id</code>.{' '}
                <span className="font-medium text-ink">Retention:</span> the worker removes traces whose start time is older than the
                window on a best-effort schedule (1–{RETENTION_MAX} days); <span className="font-medium text-ink">empty</span> keeps
                data forever.
              </p>
            </div>
          </DialogBody>
          <DialogFooter>
            <Button variant="secondary" onClick={() => onOpenChange(false)} disabled={saving} data-testid="project-form-cancel">
              Cancel
            </Button>
            <Button
              type="submit"
              variant="primary"
              loading={saving}
              data-testid="project-form-submit"
              icon={!saving ? isEdit ? <Pencil aria-hidden="true" className="h-3.5 w-3.5" /> : <Plus aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
            >
              {saving ? (isEdit ? 'Saving…' : 'Creating…') : isEdit ? 'Save changes' : 'Create project'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function ProjectCard({
  project,
  canManageProjects,
  onChangeStatus,
  onEdit,
  busy,
}: {
  project: Project;
  canManageProjects: boolean;
  onChangeStatus: (project: Project) => void;
  onEdit: (project: Project) => void;
  busy: boolean;
}) {
  const archived = project.status === 'archived';
  return (
    <article
      className={cn(
        'panel flex flex-col p-4 transition-colors sm:p-5',
        archived ? 'border-line bg-surface-2/30' : 'hover:border-line-strong',
      )}
      data-testid="project-card"
      data-project-id={project.id}
      data-project-status={project.status}
      aria-label={`Project ${project.name}`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-2.5">
          <span
            className={cn(
              'mt-0.5 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border',
              archived ? 'border-line bg-surface-2 text-faint' : 'border-accent/25 bg-accent-soft text-accent',
            )}
          >
            <FolderKanban aria-hidden="true" className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="break-words text-sm font-semibold tracking-[-0.01em] text-ink" data-testid="project-name">
                {project.name}
              </h2>
              <StatusBadge status={project.status} />
            </div>
            <p className="mt-1 font-mono text-[10px] text-faint" title={`Project ID: ${project.id}`}>
              {project.slug || project.id} <span className="text-faint/60">·</span> {shortId(project.id, 8, 4)}
            </p>
          </div>
        </div>
        <Link
          to={tracesPathForProject(project.id)}
          className="inline-flex h-7 shrink-0 items-center gap-1 rounded-lg px-1.5 text-2xs font-medium text-muted transition-colors hover:bg-surface-2 hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
          aria-label={`Open traces for ${project.name}`}
          data-testid="project-open-traces"
        >
          Open traces
          <ArrowRight aria-hidden="true" className="h-3 w-3" />
        </Link>
      </div>

      <p className={cn('mt-3 min-h-[2.25rem] text-xs leading-relaxed', project.description ? 'text-muted' : 'italic text-faint')}>
        {project.description || 'No description provided.'}
      </p>

      {archived && (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-warning/25 bg-warning-soft/50 px-2.5 py-2 text-2xs leading-relaxed text-warning">
          <Archive aria-hidden="true" className="mt-0.5 h-3 w-3 shrink-0" />
          <span>Archived — traces remain readable and exportable; new ingestion is rejected until reactivated.</span>
        </div>
      )}

      <dl className="mt-3.5 grid grid-cols-2 gap-x-4 gap-y-2 border-t border-line pt-3 text-2xs">
        <div>
          <dt className="mono-label">Retention</dt>
          <dd className="mt-0.5 flex items-center gap-1.5 text-xs text-ink/90">
            <Clock3 aria-hidden="true" className="h-3 w-3 text-faint" />
            {retentionLabel(project.retention_days)}
            <span className="text-faint">·</span>
            <span className="text-faint">{project.retention_days === null ? 'manual' : 'best effort'}</span>
          </dd>
        </div>
        <div>
          <dt className="mono-label">Created</dt>
          <dd className="mt-0.5 text-xs text-ink/90" title={formatDateTime(project.created_at)}>
            {project.created_at ? formatRelative(project.created_at) : '—'}
          </dd>
        </div>
      </dl>

      <div className="mt-3.5 flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface-2/40 px-2.5 py-2 text-2xs text-faint">
        <ShieldCheck aria-hidden="true" className="h-3 w-3 shrink-0 text-accent" />
        <span>
          Isolated by <code className="font-mono text-[10px]">project_id</code> · API keys, traces, threads and feedback stay inside
          this project
        </span>
      </div>

      <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-3.5">
        <Button asChild variant="secondary" size="sm" icon={<Waypoints aria-hidden="true" className="h-3.5 w-3.5" />}>
          <Link to={tracesPathForProject(project.id)} data-testid="project-traces-button">
            Traces
          </Link>
        </Button>
        <Button asChild variant="ghost" size="sm" icon={<KeyRound aria-hidden="true" className="h-3.5 w-3.5" />}>
          <Link to={`/api-keys?project=${encodeURIComponent(project.id)}`} data-testid="project-keys-link">
            API keys
          </Link>
        </Button>
        <div className="ml-auto flex flex-wrap items-center gap-1.5">
          {canManageProjects ? (
            <>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onEdit(project)}
                disabled={busy}
                icon={<Pencil aria-hidden="true" className="h-3.5 w-3.5" />}
                aria-label={`Edit project ${project.name}`}
                data-testid="project-edit-button"
              >
                Edit
              </Button>
              <Button
                variant={archived ? 'ghost' : 'danger'}
                size="sm"
                onClick={() => onChangeStatus(project)}
                disabled={busy}
                loading={busy}
                icon={!busy ? archived ? <ArchiveRestore aria-hidden="true" className="h-3.5 w-3.5" /> : <Archive aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
                aria-label={archived ? `Reactivate project ${project.name}` : `Archive project ${project.name}`}
                data-testid="project-status-button"
              >
                {archived ? 'Reactivate' : 'Archive'}
              </Button>
            </>
          ) : (
            <span
              className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface-2/50 px-2.5 py-1.5 text-2xs text-faint"
              title="Your organization role is Member (read-only)"
              data-testid="project-readonly-note"
            >
              <Lock aria-hidden="true" className="h-3 w-3" />
              Read-only role
            </span>
          )}
        </div>
      </div>
    </article>
  );
}

function ProjectsSkeleton() {
  return (
    <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3" aria-hidden="true" data-testid="projects-loading">
      {Array.from({ length: 3 }).map((_, i) => (
        <div key={i} className="panel p-5">
          <div className="flex items-start gap-2.5">
            <Skeleton className="h-9 w-9 rounded-xl" />
            <div className="flex-1 space-y-2">
              <Skeleton className="h-4 w-1/2" />
              <Skeleton className="h-2.5 w-2/3" />
            </div>
          </div>
          <Skeleton className="mt-3 h-8 w-full" />
          <Skeleton className="mt-4 h-10 w-full" />
          <Skeleton className="mt-4 h-8 w-full" />
        </div>
      ))}
    </div>
  );
}

export default function ProjectsPage() {
  useDocumentTitle('Projects');
  const { projects, loading, error, reload } = useProjects();
  const { memberships } = useAuth();
  const { toast } = useToast();
  const role = highestRole(memberships);
  const canManageProjects = canManage(memberships);

  const [createOpen, setCreateOpen] = React.useState(false);
  const [editTarget, setEditTarget] = React.useState<Project | null>(null);
  const [editOpen, setEditOpen] = React.useState(false);
  const [confirmTarget, setConfirmTarget] = React.useState<Project | null>(null);
  const [statusBusy, setStatusBusy] = React.useState(false);
  const [statusError, setStatusError] = React.useState<string | null>(null);

  const handleSaved = (_saved: Project, _mode: 'create' | 'edit') => {
    reload();
  };

  const requestStatusChange = (project: Project) => {
    if (!canManageProjects) return;
    setStatusError(null);
    setConfirmTarget(project);
  };

  const applyStatusChange = async () => {
    if (!confirmTarget || statusBusy) return;
    const project = confirmTarget;
    const nextStatus = project.status === 'archived' ? 'active' : 'archived';
    setStatusBusy(true);
    setStatusError(null);
    try {
      await api.patch(`/projects/${encodeURIComponent(project.id)}`, { status: nextStatus });
      toast({
        title: nextStatus === 'archived' ? 'Project archived' : 'Project reactivated',
        description:
          nextStatus === 'archived'
            ? `“${project.name}” now rejects ingestion writes. Existing traces remain readable and exportable.`
            : `“${project.name}” is active again and will accept new runs, OTLP spans and feedback.`,
        variant: 'success',
      });
      setConfirmTarget(null);
      reload();
    } catch (err) {
      const message = getErrorMessage(err);
      setStatusError(message);
      toast({ title: 'Could not update project status', description: message, variant: 'error' });
    } finally {
      setStatusBusy(false);
    }
  };

  const showSkeleton = loading && projects.length === 0 && !error;
  const targetArchiving = confirmTarget?.status === 'active';

  return (
    <div>
      <PageHeader
        title="Projects"
        description="Projects are the isolation boundary for traces, runs, threads, feedback and API keys. Manage lifecycle, retention and access here."
        actions={
          <>
            <Button
              variant="secondary"
              onClick={reload}
              loading={loading && projects.length > 0}
              icon={!(loading && projects.length > 0) ? <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              aria-label="Refresh projects"
              data-testid="projects-refresh"
            >
              <span className="hidden sm:inline">Refresh</span>
            </Button>
            <Button
              variant="primary"
              onClick={() => setCreateOpen(true)}
              disabled={!canManageProjects}
              icon={<Plus aria-hidden="true" className="h-4 w-4" />}
              title={canManageProjects ? undefined : 'Requires an owner or admin role'}
              data-testid="new-project-button"
            >
              New project
            </Button>
          </>
        }
      />

      {!canManageProjects && (
        <div
          className="mb-4 flex items-start gap-2.5 rounded-xl border border-line bg-surface-2/50 px-3.5 py-3 text-xs leading-relaxed text-muted"
          role="note"
          data-testid="projects-readonly-banner"
        >
          <Lock aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-faint" />
          <span>
            You are signed in with the <span className="font-medium text-ink">{role === 'member' ? 'Member' : role}</span> role in{' '}
            {memberships[0]?.organization_name ?? 'your organization'}. You can browse projects, traces and threads, but creating,
            editing, archiving or deleting projects and managing API keys requires an organization{' '}
            <span className="font-medium text-ink">owner</span> or <span className="font-medium text-ink">admin</span>. Ask an
            administrator if you need changes.
          </span>
        </div>
      )}

      {error && projects.length > 0 && (
        <div className="mb-4">
          <InlineError message={`Could not refresh projects: ${getErrorMessage(error)}`} onRetry={reload} />
        </div>
      )}

      {showSkeleton && <ProjectsSkeleton />}

      {error && projects.length === 0 && !showSkeleton && (
        <ErrorState title="Could not load projects" message={getErrorMessage(error)} onRetry={reload} testId="projects-error" />
      )}

      {!showSkeleton && !error && projects.length === 0 && (
        <div className="panel p-4 sm:p-5">
          <EmptyState
            icon={FolderKanban}
            title="No projects yet"
            description={
              canManageProjects
                ? 'Create your first project to start ingesting traces. Each project gets its own API keys, data scope and retention window.'
                : 'No projects are visible to your account. Ask an organization owner or admin to add you to a project workspace.'
            }
            action={
              canManageProjects ? (
                <Button variant="primary" size="sm" onClick={() => setCreateOpen(true)} icon={<Plus aria-hidden="true" className="h-3.5 w-3.5" />}>
                  Create your first project
                </Button>
              ) : undefined
            }
            testId="projects-empty"
          />
        </div>
      )}

      {projects.length > 0 && (
        <>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-muted" data-testid="projects-count">
              {projects.length} project{projects.length === 1 ? '' : 's'} visible · {projects.filter((p) => p.status === 'active').length}{' '}
              active
              {projects.some((p) => p.status === 'archived') ? ` · ${projects.filter((p) => p.status === 'archived').length} archived` : ''}
            </p>
            <p className="text-2xs text-faint">Role: {role === 'owner' ? 'Owner' : role === 'admin' ? 'Admin' : 'Member'}</p>
          </div>
          <div className={cn('grid gap-3 md:grid-cols-2 xl:grid-cols-3', loading && 'opacity-70 transition-opacity')}>
            {projects.map((project) => (
              <ProjectCard
                key={project.id}
                project={project}
                canManageProjects={canManageProjects}
                onChangeStatus={requestStatusChange}
                onEdit={(p) => {
                  setEditTarget(p);
                  setEditOpen(true);
                }}
                busy={statusBusy && confirmTarget?.id === project.id}
              />
            ))}
          </div>
        </>
      )}

      {/* Retention & lifecycle explainer */}
      <section className="panel mt-5 p-4 sm:p-5" aria-label="Retention and lifecycle" data-testid="projects-retention-info">
        <h2 className="text-sm font-semibold text-ink">Retention, archiving and deletion</h2>
        <div className="mt-3 grid gap-4 text-xs leading-relaxed text-muted md:grid-cols-3">
          <div>
            <p className="eyebrow mb-1">Retention window</p>
            <p>
              Set <span className="font-medium text-ink">1–3,650 days</span> per project, or keep data forever (empty). The ingestion
              worker periodically deletes traces whose start time is older than the cutoff on a best-effort schedule; cascaded runs,
              feedback, empty threads and old job records are removed with them. Retention is maintenance, not a compliance guarantee.
            </p>
          </div>
          <div>
            <p className="eyebrow mb-1">Archiving</p>
            <p>
              Archived projects stay readable and exportable, but run, OTLP and feedback writes are rejected with{' '}
              <code className="font-mono text-[10px]">409 project_archived</code>. Reactivate at any time. Archiving does not delete
              data.
            </p>
          </div>
          <div>
            <p className="eyebrow mb-1">Export &amp; deletion</p>
            <p>
              Export the complete NDJSON stream or permanently delete a project&apos;s trace data from{' '}
              <Link to="/settings?section=danger" className="font-medium text-accent hover:underline">
                Settings → Data &amp; danger zone
              </Link>
              . Deletion requires typing the project slug and cannot be undone.
            </p>
          </div>
        </div>
      </section>

      <ProjectFormDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        project={null}
        onSaved={handleSaved}
      />
      <ProjectFormDialog
        open={editOpen}
        onOpenChange={(open) => {
          setEditOpen(open);
          if (!open) setEditTarget(null);
        }}
        project={editTarget}
        onSaved={handleSaved}
      />

      <ConfirmDialog
        open={confirmTarget !== null}
        onOpenChange={(open) => {
          if (!open && !statusBusy) {
            setConfirmTarget(null);
            setStatusError(null);
          }
        }}
        title={targetArchiving ? `Archive “${confirmTarget?.name ?? ''}”?` : `Reactivate “${confirmTarget?.name ?? ''}”?`}
        description={
          targetArchiving
            ? 'Archiving pauses ingestion for this project. Existing traces, runs, threads, feedback and API keys remain readable and exportable, and no data is deleted. You can reactivate later.'
            : 'Reactivating makes this project active again so it will accept new runs, OTLP spans and feedback. Existing data is untouched.'
        }
        confirmLabel={targetArchiving ? 'Archive project' : 'Reactivate project'}
        onConfirm={applyStatusChange}
        destructive={Boolean(targetArchiving)}
        loading={statusBusy}
        confirmTestId="project-status-confirm"
      >
        {statusError && (
          <div role="alert" className="rounded-lg border border-danger/35 bg-danger-soft/70 px-3 py-2.5 text-xs leading-relaxed text-danger">
            {statusError}
          </div>
        )}
      </ConfirmDialog>
    </div>
  );
}
