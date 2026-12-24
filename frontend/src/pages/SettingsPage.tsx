import * as React from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  Building2,
  Check,
  CheckCircle2,
  Copy,
  Database,
  Download,
  KeyRound,
  Lock,
  Moon,
  Palette,
  Save,
  Server,
  ShieldCheck,
  Sun,
  Trash2,
  TriangleAlert,
  UserRound,
  Users,
} from 'lucide-react';
import { ApiError, api, downloadFile, getErrorMessage } from '@/lib/api';
import { formatDateTime, formatNumber, formatRelative, shortId } from '@/lib/format';
import { normalizeItems, normalizeOrganizationMember } from '@/lib/normalize';
import { canManage, isManagerRole, roleLabel } from '@/lib/permissions';
import type { DeleteProjectDataResponse, OrganizationMember } from '@/lib/types';
import { useApiQuery } from '@/hooks/useApiQuery';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { useAuth } from '@/context/auth';
import { useProjects } from '@/context/projects';
import { useTheme, type Theme } from '@/context/theme';
import { useToast } from '@/components/ui/toast';
import { PageHeader } from '@/components/ui/page-header';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Field, Input, Select } from '@/components/ui/input';
import { PasswordInput } from '@/components/ui/password-input';
import { CopyButton } from '@/components/ui/copy-button';
import { EmptyState, ErrorState, InlineError, Skeleton, Spinner } from '@/components/ui/states';
import { cn } from '@/lib/cn';

const PASSWORD_MIN = 10;
const PASSWORD_MAX = 200;

type SectionId = 'profile' | 'security' | 'organization' | 'appearance' | 'platform' | 'danger';

const SECTIONS: { id: SectionId; label: string; hint: string; icon: React.ComponentType<{ className?: string; 'aria-hidden'?: boolean | 'true' | 'false' }> }[] = [
  { id: 'profile', label: 'Profile', hint: 'Name & account', icon: UserRound },
  { id: 'security', label: 'Security', hint: 'Password', icon: KeyRound },
  { id: 'organization', label: 'Organization', hint: 'Name & members', icon: Building2 },
  { id: 'appearance', label: 'Appearance', hint: 'Theme', icon: Palette },
  { id: 'platform', label: 'Platform & data', hint: 'Version, OTLP, limits', icon: Server },
  { id: 'danger', label: 'Data & danger zone', hint: 'Export & delete', icon: TriangleAlert },
];

function isSection(value: string | null): value is SectionId {
  return value === 'profile' || value === 'security' || value === 'organization' || value === 'appearance' || value === 'platform' || value === 'danger';
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes % 1024 === 0 ? 0 : 1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(bytes % (1024 * 1024) === 0 ? 0 : 1)} MiB`;
}

function Section({
  title,
  description,
  icon: Icon,
  children,
  testId,
  danger = false,
  actions,
}: {
  title: string;
  description: string;
  icon: React.ComponentType<{ className?: string; 'aria-hidden'?: boolean | 'true' | 'false' }>;
  children: React.ReactNode;
  testId?: string;
  danger?: boolean;
  actions?: React.ReactNode;
}) {
  return (
    <section className={cn('panel overflow-hidden', danger && 'border-danger/30')} data-testid={testId} aria-label={title}>
      <div className={cn('flex flex-wrap items-start justify-between gap-3 border-b px-4 py-4 sm:px-5', danger ? 'border-danger/25 bg-danger-soft/20' : 'border-line')}>
        <div className="flex min-w-0 items-start gap-3">
          <span
            className={cn(
              'mt-0.5 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border',
              danger ? 'border-danger/30 bg-danger-soft text-danger' : 'border-accent/25 bg-accent-soft text-accent',
            )}
          >
            <Icon aria-hidden="true" className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold tracking-[-0.01em] text-ink">{title}</h2>
            <p className="mt-0.5 max-w-2xl text-xs leading-relaxed text-muted">{description}</p>
          </div>
        </div>
        {actions}
      </div>
      <div className="px-4 py-4 sm:px-5 sm:py-5">{children}</div>
    </section>
  );
}

/* -------------------------------- Profile -------------------------------- */

function ProfileSection() {
  const { user, memberships, refreshMe } = useAuth();
  const { toast } = useToast();
  const [name, setName] = React.useState(user?.name ?? '');
  const [fieldError, setFieldError] = React.useState<string | null>(null);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [saved, setSaved] = React.useState(false);

  React.useEffect(() => {
    setName(user?.name ?? '');
  }, [user?.name]);

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setFieldError(null);
    setFormError(null);
    setSaved(false);
    const trimmed = name.trim();
    if (!trimmed) {
      setFieldError('Enter a display name.');
      return;
    }
    if (trimmed.length > 120) {
      setFieldError('Keep your display name to 120 characters or fewer.');
      return;
    }
    setSaving(true);
    try {
      const raw = await api.patch<unknown>('/auth/me', { name: trimmed });
      const savedUser = (raw as { user?: { name?: string } } | null)?.user;
      await refreshMe();
      setName(savedUser?.name ?? trimmed);
      setSaved(true);
      toast({ title: 'Profile updated', description: 'Your display name was saved.', variant: 'success' });
    } catch (err) {
      if (err instanceof ApiError && err.fields?.name) setFieldError(err.fields.name);
      setFormError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  if (!user) return null;
  const role = memberships[0]?.role ?? 'member';
  const dirty = name.trim() !== (user.name ?? '').trim();

  return (
    <div className="space-y-4">
      <Section
        title="Your profile"
        description="Update how your name appears on feedback, members and audit context. Email and role are managed by your organization."
        icon={UserRound}
        testId="settings-profile"
      >
        <form onSubmit={handleSubmit} noValidate className="space-y-4" aria-label="Profile form" data-testid="profile-form">
          {formError && (
            <div role="alert" data-testid="profile-error" className="rounded-xl border border-danger/35 bg-danger-soft/70 px-3.5 py-2.5 text-xs leading-relaxed text-danger">
              {formError}
            </div>
          )}
          {saved && !dirty && (
            <div role="status" className="flex items-center gap-2 rounded-xl border border-success/30 bg-success-soft/60 px-3.5 py-2.5 text-xs text-success">
              <CheckCircle2 aria-hidden="true" className="h-3.5 w-3.5" />
              Your display name is up to date.
            </div>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Display name" htmlFor="settings-name" error={fieldError ?? undefined} hint="Shown on your feedback rows">
              <Input
                id="settings-name"
                name="name"
                autoComplete="name"
                placeholder="Your name"
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  setSaved(false);
                  setFieldError(null);
                }}
                invalid={Boolean(fieldError)}
                aria-describedby={fieldError ? 'settings-name-error' : undefined}
                disabled={saving}
                data-testid="profile-name-input"
              />
            </Field>
            <Field label="Email address" htmlFor="settings-email" hint="Read-only in v0.1.1">
              <Input id="settings-email" type="email" value={user.email} readOnly disabled aria-label="Email address (read-only)" />
            </Field>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
            <p className="text-2xs text-faint">Changes apply to new feedback you submit; existing rows keep their recorded label.</p>
            <Button
              type="submit"
              variant="primary"
              loading={saving}
              disabled={!dirty && !fieldError}
              icon={!saving ? <Save aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
              data-testid="profile-save"
            >
              {saving ? 'Saving…' : 'Save profile'}
            </Button>
          </div>
        </form>
      </Section>

      <Section
        title="Account details"
        description="Identity and membership facts returned by the API for this session."
        icon={ShieldCheck}
        testId="settings-account-details"
      >
        <dl className="grid gap-x-6 gap-y-4 text-xs sm:grid-cols-2 xl:grid-cols-4">
          <div>
            <dt className="mono-label mb-1.5">User ID</dt>
            <dd className="flex items-center gap-1">
              <span className="font-mono text-[11px] text-muted" title={user.id}>
                {shortId(user.id, 10, 6)}
              </span>
              <CopyButton value={user.id} label="user ID" />
            </dd>
          </div>
          <div>
            <dt className="mono-label mb-1.5">Organization role</dt>
            <dd className="flex flex-wrap items-center gap-1.5">
              <Badge tone={role === 'owner' ? 'accent' : role === 'admin' ? 'info' : 'neutral'}>{roleLabel(role)}</Badge>
              <span className="text-muted">{memberships[0]?.organization_name ?? '—'}</span>
            </dd>
          </div>
          <div>
            <dt className="mono-label mb-1.5">Instance administrator</dt>
            <dd>
              {user.is_instance_admin ? (
                <Badge tone="violet">Yes — can create users</Badge>
              ) : (
                <span className="text-muted">No</span>
              )}
            </dd>
          </div>
          <div>
            <dt className="mono-label mb-1.5">Member since</dt>
            <dd className="text-muted" title={user.created_at}>
              {user.created_at ? formatDateTime(user.created_at) : '—'}
            </dd>
          </div>
        </dl>
        <p className="mt-4 flex items-start gap-2 rounded-xl border border-line bg-surface-2/40 px-3.5 py-3 text-2xs leading-relaxed text-muted">
          <ShieldCheck aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" />
          <span>
            Instance administrators can create users, but they do not automatically gain project access — project visibility still
            comes from organization membership. Owners and admins manage projects, API keys, organization settings and data deletion;
            members are read-only.
          </span>
        </p>
      </Section>
    </div>
  );
}

/* -------------------------------- Security ------------------------------- */

function SecuritySection() {
  const { toast } = useToast();
  const [current, setCurrent] = React.useState('');
  const [next, setNext] = React.useState('');
  const [confirm, setConfirm] = React.useState('');
  const [errors, setErrors] = React.useState<{ current?: string; next?: string; confirm?: string }>({});
  const [formError, setFormError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [success, setSuccess] = React.useState(false);

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setSuccess(false);
    setFormError(null);
    const nextErrors: { current?: string; next?: string; confirm?: string } = {};
    if (!current) nextErrors.current = 'Enter your current password.';
    if (!next) nextErrors.next = 'Choose a new password.';
    else if (next.length < PASSWORD_MIN) nextErrors.next = `Use at least ${PASSWORD_MIN} characters.`;
    else if (next.length > PASSWORD_MAX) nextErrors.next = `Use ${PASSWORD_MAX} characters or fewer.`;
    else if (current && next === current) nextErrors.next = 'Choose a password different from your current one.';
    if (!confirm) nextErrors.confirm = 'Confirm your new password.';
    else if (confirm !== next) nextErrors.confirm = 'Passwords do not match.';
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) return;
    setSaving(true);
    try {
      await api.post(
        '/auth/change-password',
        { current_password: current, new_password: next },
        { skipAuthHandler: true },
      );
      setCurrent('');
      setNext('');
      setConfirm('');
      setErrors({});
      setSuccess(true);
      toast({
        title: 'Password changed',
        description: 'Your other sessions were revoked. This session remains signed in.',
        variant: 'success',
      });
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.fields) {
          setErrors({
            current: err.fields.current_password ?? err.fields.old_password,
            next: err.fields.new_password,
            confirm: err.fields.confirm_password,
          });
        }
        if (err.status === 401 || err.status === 403 || err.code === 'invalid_credentials' || err.code === 'invalid_password') {
          setErrors((prev) => ({ ...prev, current: prev.current ?? 'Current password is incorrect.' }));
        }
      }
      setFormError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Section
      title="Change password"
      description="Passwords are stored with salted scrypt and never in plaintext. Changing your password revokes your other sessions."
      icon={KeyRound}
      testId="settings-security"
    >
      {success && (
        <div role="status" data-testid="password-changed" className="mb-4 flex items-start gap-2 rounded-xl border border-success/30 bg-success-soft/60 px-3.5 py-2.5 text-xs leading-relaxed text-success">
          <CheckCircle2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
          <span>Password updated. Other sessions were signed out; this session stays active.</span>
        </div>
      )}
      {formError && (
        <div role="alert" data-testid="password-error" className="mb-4 rounded-xl border border-danger/35 bg-danger-soft/70 px-3.5 py-2.5 text-xs leading-relaxed text-danger">
          {formError}
        </div>
      )}
      <form onSubmit={handleSubmit} noValidate className="space-y-4" aria-label="Change password form" data-testid="change-password-form">
        <div className="max-w-md">
          <Field label="Current password" htmlFor="current-password" error={errors.current}>
            <PasswordInput
              id="current-password"
              name="current_password"
              autoComplete="current-password"
              placeholder="Your current password"
              value={current}
              onChange={(e) => {
                setCurrent(e.target.value);
                setErrors((er) => ({ ...er, current: undefined }));
                setSuccess(false);
              }}
              invalid={Boolean(errors.current)}
              aria-describedby={errors.current ? 'current-password-error' : undefined}
              disabled={saving}
              data-testid="current-password-input"
            />
          </Field>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="New password" htmlFor="new-password" error={errors.next} hint={`${PASSWORD_MIN}–${PASSWORD_MAX} characters`}>
            <PasswordInput
              id="new-password"
              name="new_password"
              autoComplete="new-password"
              placeholder="At least 10 characters"
              value={next}
              onChange={(e) => {
                setNext(e.target.value);
                setErrors((er) => ({ ...er, next: undefined }));
                setSuccess(false);
              }}
              invalid={Boolean(errors.next)}
              aria-describedby={errors.next ? 'new-password-error' : undefined}
              disabled={saving}
              data-testid="new-password-input"
            />
          </Field>
          <Field label="Confirm new password" htmlFor="confirm-password" error={errors.confirm}>
            <PasswordInput
              id="confirm-password"
              name="confirm_password"
              autoComplete="new-password"
              placeholder="Repeat the new password"
              value={confirm}
              onChange={(e) => {
                setConfirm(e.target.value);
                setErrors((er) => ({ ...er, confirm: undefined }));
                setSuccess(false);
              }}
              invalid={Boolean(errors.confirm)}
              aria-describedby={errors.confirm ? 'confirm-password-error' : undefined}
              disabled={saving}
              data-testid="confirm-password-input"
            />
          </Field>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
          <ul className="space-y-1 text-2xs text-faint">
            <li>• Use {PASSWORD_MIN}–{PASSWORD_MAX} characters. A passphrase works well.</li>
            <li>• Other sessions are revoked; this browser stays signed in.</li>
          </ul>
          <Button
            type="submit"
            variant="primary"
            loading={saving}
            icon={!saving ? <Lock aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
            data-testid="change-password-submit"
          >
            {saving ? 'Updating password…' : 'Update password'}
          </Button>
        </div>
      </form>
    </Section>
  );
}

/* ------------------------------ Organization ----------------------------- */

function OrganizationSection() {
  const { user, memberships, refreshMe } = useAuth();
  const { toast } = useToast();
  const [orgId, setOrgId] = React.useState<string>(memberships[0]?.organization_id ?? '');
  const membership = memberships.find((m) => m.organization_id === orgId) ?? memberships[0] ?? null;
  const activeOrgId = membership?.organization_id ?? '';

  React.useEffect(() => {
    if (!memberships.some((m) => m.organization_id === orgId)) {
      setOrgId(memberships[0]?.organization_id ?? '');
    }
  }, [memberships, orgId]);

  const [orgName, setOrgName] = React.useState(membership?.organization_name ?? '');
  const [fieldError, setFieldError] = React.useState<string | null>(null);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [saving, setSaving] = React.useState(false);

  React.useEffect(() => {
    setOrgName(membership?.organization_name ?? '');
    setFieldError(null);
    setFormError(null);
  }, [membership?.organization_id, membership?.organization_name]);

  const role = membership?.role ?? 'member';
  const canEditOrg = isManagerRole(role);
  const dirty = orgName.trim() !== (membership?.organization_name ?? '').trim();

  const membersQuery = useApiQuery(activeOrgId ? `org-members:${activeOrgId}` : null, (signal) =>
    api
      .get<unknown>(`/organizations/${encodeURIComponent(activeOrgId)}/members`, { signal })
      .then((raw) => normalizeItems(raw, 'items', normalizeOrganizationMember)),
  );
  const members: OrganizationMember[] = membersQuery.data ?? [];

  const handleRename = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving || !activeOrgId || !canEditOrg) return;
    setFieldError(null);
    setFormError(null);
    const trimmed = orgName.trim();
    if (!trimmed) {
      setFieldError('Enter an organization name.');
      return;
    }
    if (trimmed.length > 120) {
      setFieldError('Keep the organization name to 120 characters or fewer.');
      return;
    }
    setSaving(true);
    try {
      const raw = await api.patch<unknown>(`/organizations/${encodeURIComponent(activeOrgId)}`, { name: trimmed });
      const returned = (raw as { organization?: { name?: string } } | null)?.organization;
      await refreshMe();
      setOrgName(returned?.name ?? trimmed);
      toast({ title: 'Organization renamed', description: `The organization is now “${returned?.name ?? trimmed}”.`, variant: 'success' });
    } catch (err) {
      if (err instanceof ApiError && err.fields?.name) setFieldError(err.fields.name);
      setFormError(getErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <Section
        title="Organization"
        description="Rename your organization and review its members. Owners and admins can rename; all members can view the roster."
        icon={Building2}
        testId="settings-organization"
        actions={
          memberships.length > 1 ? (
            <label className="flex items-center gap-2 text-2xs text-faint">
              <span>Organization</span>
              <Select
                aria-label="Organization"
                value={activeOrgId}
                onChange={(e) => setOrgId(e.target.value)}
                className="h-8 w-[200px] text-xs"
                data-testid="org-select"
              >
                {memberships.map((m) => (
                  <option key={m.organization_id} value={m.organization_id}>
                    {m.organization_name}
                  </option>
                ))}
              </Select>
            </label>
          ) : undefined
        }
      >
        <form onSubmit={handleRename} noValidate className="space-y-4" aria-label="Rename organization form" data-testid="org-rename-form">
          {formError && (
            <div role="alert" data-testid="org-error" className="rounded-xl border border-danger/35 bg-danger-soft/70 px-3.5 py-2.5 text-xs leading-relaxed text-danger">
              {formError}
            </div>
          )}
          {!canEditOrg && (
            <div
              className="flex items-start gap-2.5 rounded-xl border border-line bg-surface-2/50 px-3.5 py-3 text-xs leading-relaxed text-muted"
              role="note"
              data-testid="org-readonly-note"
            >
              <Lock aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-faint" />
              <span>
                You are a <span className="font-medium text-ink">Member</span> of {membership?.organization_name ?? 'this organization'}.
                Only an owner or admin can rename the organization. You can still view its members below.
              </span>
            </div>
          )}
          <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
            <Field label="Organization name" htmlFor="org-name" error={fieldError ?? undefined} className="w-full sm:max-w-md">
              <Input
                id="org-name"
                name="organization_name"
                placeholder="Organization name"
                value={orgName}
                onChange={(e) => {
                  setOrgName(e.target.value);
                  setFieldError(null);
                }}
                invalid={Boolean(fieldError)}
                aria-describedby={fieldError ? 'org-name-error' : undefined}
                disabled={saving || !canEditOrg}
                data-testid="org-name-input"
              />
            </Field>
            {canEditOrg && (
              <Button
                type="submit"
                variant="primary"
                loading={saving}
                disabled={!dirty}
                icon={!saving ? <Save aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
                data-testid="org-save"
              >
                {saving ? 'Saving…' : 'Save organization'}
              </Button>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-1.5 border-t border-line pt-3.5 text-2xs text-faint">
            <span className="inline-flex items-center gap-1.5">
              <span className="mono-label">Org ID</span>
              <span className="font-mono text-[10px] text-muted" title={activeOrgId}>
                {shortId(activeOrgId, 10, 6)}
              </span>
              <CopyButton value={activeOrgId} label="organization ID" />
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="mono-label">Your role</span>
              <Badge tone={role === 'owner' ? 'accent' : role === 'admin' ? 'info' : 'neutral'}>{roleLabel(role)}</Badge>
            </span>
            {membership?.organization_slug && (
              <span className="inline-flex items-center gap-1.5">
                <span className="mono-label">Slug</span>
                <span className="font-mono text-[10px] text-muted">{membership.organization_slug}</span>
              </span>
            )}
          </div>
        </form>
      </Section>

      <Section
        title="Members"
        description="Everyone with a membership in this organization. Roles are organization-wide: owners and admins manage; members read."
        icon={Users}
        testId="settings-members"
        actions={
          membersQuery.loading && membersQuery.data ? (
            <span className="inline-flex items-center gap-1.5 text-2xs text-faint">
              <Spinner className="h-3 w-3" /> Updating…
            </span>
          ) : membersQuery.data ? (
            <Badge tone="neutral">{members.length} member{members.length === 1 ? '' : 's'}</Badge>
          ) : undefined
        }
      >
        {membersQuery.error && membersQuery.data && (
          <div className="mb-3">
            <InlineError message={`Could not refresh members: ${getErrorMessage(membersQuery.error)}`} onRetry={membersQuery.reload} />
          </div>
        )}
        {membersQuery.initialLoading && (
          <div className="space-y-2" aria-hidden="true">
            {Array.from({ length: 3 }).map((_, i) => (
              <div key={i} className="flex items-center gap-4 rounded-xl border border-line p-3">
                <Skeleton className="h-8 w-8 rounded-lg" />
                <div className="flex-1 space-y-1.5">
                  <Skeleton className="h-3 w-36" />
                  <Skeleton className="h-2.5 w-48" />
                </div>
                <Skeleton className="h-5 w-16 rounded-full" />
              </div>
            ))}
          </div>
        )}
        {membersQuery.error && !membersQuery.data && (
          <ErrorState compact title="Could not load members" message={getErrorMessage(membersQuery.error)} onRetry={membersQuery.reload} testId="members-error" />
        )}
        {membersQuery.data && members.length === 0 && (
          <EmptyState compact icon={Users} title="No members returned" description="The API returned an empty roster for this organization." testId="members-empty" />
        )}
        {membersQuery.data && members.length > 0 && (
          <div className="overflow-x-auto rounded-xl border border-line">
            <table className="w-full min-w-[560px] text-left" aria-label="Organization members" data-testid="org-members-table">
              <thead>
                <tr className="border-b border-line bg-surface-2/50 text-2xs uppercase tracking-[0.08em] text-faint">
                  <th scope="col" className="px-4 py-2.5 font-medium">Member</th>
                  <th scope="col" className="px-3 py-2.5 font-medium">Email</th>
                  <th scope="col" className="px-3 py-2.5 font-medium">Role</th>
                  <th scope="col" className="px-3 py-2.5 pr-4 text-right font-medium">Joined</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {members.map((member) => {
                  const isYou = member.user_id === user?.id;
                  const initials = (member.name || member.email || '?')
                    .trim()
                    .split(/\s+/)
                    .slice(0, 2)
                    .map((part) => part[0]?.toUpperCase() ?? '')
                    .join('');
                  return (
                    <tr key={member.user_id || member.email} data-testid="member-row" data-role={member.role} className="transition-colors hover:bg-surface-2/40">
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-2.5">
                          <span
                            className={cn(
                              'inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border text-[11px] font-semibold',
                              isYou ? 'border-accent/30 bg-accent-soft text-accent' : 'border-line bg-surface-2 text-muted',
                            )}
                          >
                            {initials || '?'}
                          </span>
                          <span className="min-w-0">
                            <span className="flex items-center gap-1.5 text-xs font-medium text-ink">
                              <span className="truncate">{member.name}</span>
                              {isYou && <span className="rounded border border-accent/30 bg-accent-soft px-1 py-px text-[9px] font-medium uppercase tracking-wide text-accent">you</span>}
                            </span>
                            <span className="mt-0.5 block font-mono text-[10px] text-faint" title={member.user_id}>
                              {shortId(member.user_id, 8, 4)}
                            </span>
                          </span>
                        </div>
                      </td>
                      <td className="px-3 py-3">
                        <span className="break-all text-xs text-muted">{member.email}</span>
                      </td>
                      <td className="px-3 py-3">
                        <Badge tone={member.role === 'owner' ? 'accent' : member.role === 'admin' ? 'info' : 'neutral'}>{roleLabel(member.role)}</Badge>
                      </td>
                      <td className="whitespace-nowrap px-3 py-3 pr-4 text-right text-xs text-muted" title={member.joined_at ? formatDateTime(member.joined_at) : undefined}>
                        {member.joined_at ? formatRelative(member.joined_at) : '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <p className="mt-3 flex items-start gap-2 text-2xs leading-relaxed text-faint">
          <ShieldCheck aria-hidden="true" className="mt-px h-3 w-3 shrink-0" />
          Members can read projects, traces, threads, dashboard and export data. Owners and admins additionally manage projects, API
          keys, organization settings and project data deletion.
        </p>
      </Section>
    </div>
  );
}

/* ------------------------------- Appearance ------------------------------ */

function AppearanceSection() {
  const { theme, setTheme } = useTheme();
  const options: { value: Theme; label: string; icon: React.ComponentType<{ className?: string; 'aria-hidden'?: boolean | 'true' | 'false' }>; description: string; preview: string }[] = [
    { value: 'dark', label: 'Dark', icon: Moon, description: 'Deep charcoal/navy surfaces with an emerald accent. Default for low-light console work.', preview: 'bg-[#0b121b] border-[#263445]' },
    { value: 'light', label: 'Light', icon: Sun, description: 'Soft off-white surfaces with high-contrast ink for bright rooms and printing.', preview: 'bg-[#f6f8fa] border-[#cbd5e1]' },
  ];
  return (
    <Section
      title="Appearance"
      description="Choose how the console looks. Your choice is saved in this browser and applied before the first paint to avoid flashes."
      icon={Palette}
      testId="settings-appearance"
    >
      <fieldset>
        <legend className="sr-only">Theme</legend>
        <div className="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label="Theme">
          {options.map(({ value, label, icon: Icon, description, preview }) => {
            const selected = theme === value;
            return (
              <label
                key={value}
                htmlFor={`theme-${value}`}
                data-testid={`theme-card-${value}`}
                className={cn(
                  'group relative flex cursor-pointer items-start gap-3 rounded-xl border p-4 transition-colors focus-within:ring-2 focus-within:ring-accent/60 focus-within:ring-offset-2 focus-within:ring-offset-canvas',
                  selected ? 'border-accent/50 bg-accent-soft/30' : 'border-line bg-surface-2/30 hover:border-line-strong hover:bg-surface-2/60',
                )}
              >
                <input
                  id={`theme-${value}`}
                  type="radio"
                  name="theme"
                  value={value}
                  checked={selected}
                  onChange={() => setTheme(value)}
                  className="sr-only"
                  data-testid={`theme-option-${value}`}
                />
                <span className={cn('flex h-16 w-24 shrink-0 flex-col gap-1.5 overflow-hidden rounded-lg border p-2', preview)} aria-hidden="true">
                  <span className="flex items-center gap-1">
                    <span className={cn('h-2 w-2 rounded-full', value === 'dark' ? 'bg-[#34d399]' : 'bg-[#059669]')} />
                    <span className={cn('h-1.5 w-8 rounded-full', value === 'dark' ? 'bg-[#334155]' : 'bg-[#cbd5e1]')} />
                  </span>
                  <span className={cn('h-1.5 w-full rounded-full', value === 'dark' ? 'bg-[#1e293b]' : 'bg-[#e2e8f0]')} />
                  <span className={cn('h-1.5 w-3/4 rounded-full', value === 'dark' ? 'bg-[#1e293b]' : 'bg-[#e2e8f0]')} />
                  <span className={cn('mt-auto h-3 w-10 rounded', value === 'dark' ? 'bg-[#34d399]/70' : 'bg-[#059669]/80')} />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-2 text-sm font-medium text-ink">
                      <Icon aria-hidden="true" className="h-4 w-4 text-muted" />
                      {label}
                    </span>
                    <span
                      className={cn(
                        'inline-flex h-5 w-5 items-center justify-center rounded-full border transition-colors',
                        selected ? 'border-accent bg-accent text-accent-ink' : 'border-line-strong bg-surface-2 text-transparent',
                      )}
                      aria-hidden="true"
                    >
                      <Check className="h-3 w-3" />
                    </span>
                  </span>
                  <span className="mt-1.5 block text-2xs leading-relaxed text-muted">{description}</span>
                  {selected && <span className="mt-2 block text-2xs font-medium text-accent">Currently active</span>}
                </span>
              </label>
            );
          })}
        </div>
      </fieldset>
      <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-line bg-surface-2/40 px-3.5 py-3 text-2xs leading-relaxed text-muted">
        <span className="inline-flex items-center gap-1.5">
          <Sun aria-hidden="true" className="h-3.5 w-3.5 text-faint" />
          The sun/moon button in the top bar toggles the theme at any time.
        </span>
        <span className="inline-flex items-center gap-1.5">
          <Database aria-hidden="true" className="h-3.5 w-3.5 text-faint" />
          Stored locally as <code className="font-mono text-[10px]">opensmith.theme</code> — no server round trip.
        </span>
      </div>
    </Section>
  );
}

/* --------------------------- Platform & data ----------------------------- */

function PlatformSection() {
  const { meta } = useAuth();
  const origin = typeof window !== 'undefined' ? window.location.origin : '';
  const otlpBase = meta?.otlp?.endpoint_base ?? '/api/v1/otlp';
  const otlpEndpoint = meta?.otlp?.endpoint ?? '/api/v1/otlp/v1/traces';
  const otlpBaseUrl = `${origin}${otlpBase}`;
  const otlpEndpointUrl = `${origin}${otlpEndpoint}`;
  const protocols = meta?.otlp?.protocols ?? ['http/protobuf', 'http/json'];
  const transport = meta?.otlp?.transport ?? 'http';
  const limits = (meta?.limits ?? {}) as Record<string, unknown>;
  const limitRows: { key: string; label: string; bytes?: boolean }[] = [
    { key: 'max_payload_bytes', label: 'Per-run JSON payload', bytes: true },
    { key: 'max_batch_bytes', label: 'Batch request body', bytes: true },
    { key: 'max_batch_events', label: 'Events per batch', bytes: false },
    { key: 'max_string_chars', label: 'Max string length', bytes: false },
    { key: 'otlp_max_body_bytes', label: 'OTLP request body', bytes: true },
  ];
  const envSnippet = [
    `OTEL_EXPORTER_OTLP_ENDPOINT=${otlpBaseUrl}`,
    `OTEL_EXPORTER_OTLP_HEADERS=Authorization=Bearer <YOUR_API_KEY>`,
    `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf`,
  ].join('\n');
  const restBase = `${origin}/api/v1`;

  return (
    <div className="space-y-4">
      <Section
        title="Platform"
        description="Version and protocol facts reported by the running OpenSmith API. Use these when configuring SDKs or OTLP exporters."
        icon={Server}
        testId="settings-platform"
      >
        <dl className="grid gap-x-6 gap-y-4 text-xs sm:grid-cols-2 xl:grid-cols-4" data-testid="platform-info">
          <div>
            <dt className="mono-label mb-1.5">API version</dt>
            <dd className="font-mono text-[13px] font-medium text-ink" data-testid="platform-version">
              {meta?.version ?? '0.1.1'}
            </dd>
          </div>
          <div>
            <dt className="mono-label mb-1.5">Data format version</dt>
            <dd className="font-mono text-[13px] font-medium text-ink" data-testid="platform-data-format">
              {meta?.data_format_version ?? '1'}
            </dd>
          </div>
          <div>
            <dt className="mono-label mb-1.5">OTLP transport</dt>
            <dd>
              <Badge tone="accent" className="font-mono">
                {transport}
              </Badge>
              <span className="ml-1.5 text-muted">traces only</span>
            </dd>
          </div>
          <div>
            <dt className="mono-label mb-1.5">Data format</dt>
            <dd className="font-mono text-[11px] text-muted">opensmith.data_format.v1</dd>
          </div>
          <div className="sm:col-span-2">
            <dt className="mono-label mb-1.5">OTLP traces endpoint (POST)</dt>
            <dd className="flex flex-wrap items-center gap-1.5" data-testid="otlp-endpoint">
              <code className="break-all rounded-md border border-line bg-surface-2 px-2 py-1 font-mono text-[11px] text-ink/90">
                {otlpEndpointUrl}
              </code>
              <CopyButton value={otlpEndpointUrl} label="OTLP endpoint" showLabel testId="copy-otlp-endpoint" />
            </dd>
            <p className="mt-1.5 text-2xs leading-relaxed text-faint">
              Exporters configured with <code className="font-mono">OTEL_EXPORTER_OTLP_ENDPOINT={otlpBaseUrl}</code> append{' '}
              <code className="font-mono">/v1/traces</code> automatically.
            </p>
          </div>
          <div className="sm:col-span-2">
            <dt className="mono-label mb-1.5">REST API base</dt>
            <dd className="flex flex-wrap items-center gap-1.5">
              <code className="break-all rounded-md border border-line bg-surface-2 px-2 py-1 font-mono text-[11px] text-ink/90">{restBase}</code>
              <CopyButton value={restBase} label="REST API base" showLabel testId="copy-rest-base" />
            </dd>
          </div>
        </dl>

        <div className="mt-5 flex flex-wrap items-center gap-1.5 border-t border-line pt-4">
          <span className="mono-label mr-1">Accepted OTLP protocols</span>
          {protocols.map((protocol) => (
            <Badge key={protocol} tone="info" className="font-mono">
              {protocol}
            </Badge>
          ))}
          <Badge tone="neutral" className="font-mono">
            Content-Encoding: gzip
          </Badge>
        </div>
        <p className="mt-2 text-2xs leading-relaxed text-faint">
          OTLP/HTTP traces only — protobuf (<code className="font-mono">application/x-protobuf</code>) and JSON (
          <code className="font-mono">application/json</code>). Not supported in v0.1.1: OTLP/gRPC, OTLP metrics and OTLP logs (other
          signals return 404). Re-exporting the same batch is idempotent.
        </p>
      </Section>

      <Section
        title="OTLP exporter setup"
        description="Standard OpenTelemetry HTTP exporter environment variables. Send traces to the web origin so nginx can proxy them to the API."
        icon={Copy}
        testId="settings-otlp-setup"
      >
        <div className="overflow-hidden rounded-xl border border-line bg-surface-2/50">
          <div className="flex items-center justify-between gap-2 border-b border-line bg-surface-2/80 px-3 py-2">
            <span className="mono-label">Environment variables</span>
            <CopyButton value={envSnippet} label="OTLP environment snippet" showLabel testId="copy-otlp-env" />
          </div>
          <pre className="code-scroll overflow-x-auto px-4 py-3 font-mono text-[11px] leading-relaxed text-muted">
            <span className="text-info">OTEL_EXPORTER_OTLP_ENDPOINT</span>=<span className="text-accent">{otlpBaseUrl}</span>
            {'\n'}
            <span className="text-info">OTEL_EXPORTER_OTLP_HEADERS</span>=Authorization=Bearer <span className="text-warning">&lt;YOUR_API_KEY&gt;</span>
            {'\n'}
            <span className="text-info">OTEL_EXPORTER_OTLP_PROTOCOL</span>=http/protobuf
          </pre>
        </div>
        <ul className="mt-3 space-y-1.5 text-2xs leading-relaxed text-muted">
          <li>• Create a project-scoped API key with the <code className="font-mono">ingest</code> scope on the API Keys page.</li>
          <li>• Requests with <code className="font-mono">Content-Encoding: gzip</code> pass through the proxy unchanged; OTLP bodies are accepted up to the OTLP body limit.</li>
          <li>• The nginx edge enforces a 5 MiB request cap for every endpoint; OTLP limits are lower and reported above.</li>
          <li>• This is not a claim of full OpenTelemetry compatibility: only the traces signal and documented mappings are supported.</li>
        </ul>
      </Section>

      <Section
        title="Ingestion limits & data format"
        description="Limits applied by the API before jobs are durably enqueued. Oversized payloads are rejected with a clear error code."
        icon={Database}
        testId="settings-limits"
      >
        <dl className="grid gap-x-6 gap-y-4 text-xs sm:grid-cols-2 xl:grid-cols-3">
          {limitRows.map((row) => {
            const value = limits[row.key];
            const numeric = typeof value === 'number' && Number.isFinite(value) ? value : null;
            return (
              <div key={row.key} className="rounded-xl border border-line bg-surface-2/40 px-3.5 py-3">
                <dt className="mono-label mb-1">{row.label}</dt>
                <dd className="font-mono text-[13px] font-medium text-ink" data-testid={`limit-${row.key}`}>
                  {numeric === null ? '—' : row.bytes ? `${formatBytes(numeric)}` : formatNumber(numeric)}
                </dd>
                <p className="mt-1 font-mono text-[10px] text-faint">{row.key}</p>
              </div>
            );
          })}
        </dl>
        <p className="mt-3 text-2xs leading-relaxed text-faint">
          Wire format version <span className="font-mono text-muted">{meta?.data_format_version ?? '1'}</span> is additive within v1;
          breaking changes require a new data format version. SDKs reject unsupported major versions reported by{' '}
          <code className="font-mono">/meta</code>.
        </p>
      </Section>
    </div>
  );
}

/* ------------------------------ Data & danger ---------------------------- */

function DeleteCounts({ deleted }: { deleted: DeleteProjectDataResponse['deleted'] }) {
  const rows: { key: string; label: string }[] = [
    { key: 'traces', label: 'Traces' },
    { key: 'runs', label: 'Runs' },
    { key: 'threads', label: 'Threads' },
    { key: 'feedback', label: 'Feedback' },
    { key: 'jobs', label: 'Ingestion jobs' },
    { key: 'batches', label: 'Ingestion batches' },
  ];
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
      {rows.map((row) => (
        <div key={row.key} className="rounded-lg border border-line bg-surface-2/50 px-2.5 py-2">
          <p className="mono-label">{row.label}</p>
          <p className="mt-0.5 tabular text-sm font-semibold text-ink" data-testid={`deleted-${row.key}`}>
            {formatNumber(deleted[row.key] ?? 0)}
          </p>
        </div>
      ))}
    </div>
  );
}

function DangerSection() {
  const { memberships } = useAuth();
  const { projects, selectedProject } = useProjects();
  const { toast } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const projectParam = searchParams.get('project') ?? '';
  const [projectId, setProjectId] = React.useState<string>(() => {
    if (projectParam && projects.some((p) => p.id === projectParam)) return projectParam;
    if (selectedProject && projects.some((p) => p.id === selectedProject.id)) return selectedProject.id;
    return projects[0]?.id ?? '';
  });

  React.useEffect(() => {
    if (projectParam && projects.some((p) => p.id === projectParam) && projectParam !== projectId) {
      setProjectId(projectParam);
    } else if (!projects.some((p) => p.id === projectId)) {
      setProjectId(projects.find((p) => p.id === selectedProject?.id)?.id ?? projects[0]?.id ?? '');
    }
  }, [projectParam, projects, projectId, selectedProject?.id]);

  const project = projects.find((p) => p.id === projectId) ?? null;
  const canDelete = canManage(memberships);
  const role = memberships[0]?.role ?? 'member';

  const [confirmText, setConfirmText] = React.useState('');
  const [deleting, setDeleting] = React.useState(false);
  const [deleteError, setDeleteError] = React.useState<string | null>(null);
  const [deleteResult, setDeleteResult] = React.useState<DeleteProjectDataResponse | null>(null);
  const [exporting, setExporting] = React.useState(false);
  const [exportError, setExportError] = React.useState<string | null>(null);
  const [lastExport, setLastExport] = React.useState<{ filename: string; bytes: number } | null>(null);

  React.useEffect(() => {
    setConfirmText('');
    setDeleteError(null);
    setDeleteResult(null);
    setExportError(null);
    setLastExport(null);
  }, [projectId]);

  const selectProject = (id: string) => {
    setProjectId(id);
    const next = new URLSearchParams(searchParams);
    next.set('section', 'danger');
    next.set('project', id);
    setSearchParams(next, { replace: true });
  };

  const handleExport = async () => {
    if (!project || exporting) return;
    setExportError(null);
    setExporting(true);
    try {
      const fallback = `opensmith-${project.slug || 'project'}.ndjson`;
      const result = await downloadFile(`/projects/${encodeURIComponent(project.id)}/export`, fallback);
      setLastExport(result);
      toast({
        title: 'Export downloaded',
        description: `${result.filename} · ${formatBytes(result.bytes)} of NDJSON`,
        variant: 'success',
      });
    } catch (err) {
      setExportError(getErrorMessage(err));
      toast({ title: 'Export failed', description: getErrorMessage(err), variant: 'error' });
    } finally {
      setExporting(false);
    }
  };

  const handleDelete = async () => {
    if (!project || deleting || !canDelete) return;
    if (confirmText.trim() !== project.slug) {
      setDeleteError(`Type the project slug exactly (${project.slug}) to confirm deletion.`);
      return;
    }
    setDeleting(true);
    setDeleteError(null);
    setDeleteResult(null);
    try {
      const raw = await api.delete<DeleteProjectDataResponse>(`/projects/${encodeURIComponent(project.id)}/data`, {
        query: { confirm: project.slug },
      });
      const result: DeleteProjectDataResponse = {
        deleted: raw?.deleted ?? {},
        project_id: raw?.project_id ?? project.id,
        deleted_at: raw?.deleted_at,
      };
      setDeleteResult(result);
      setConfirmText('');
      toast({
        title: 'Project data deleted',
        description: `Removed ${formatNumber(result.deleted.traces ?? 0)} traces and ${formatNumber(result.deleted.runs ?? 0)} runs from “${project.name}”.`,
        variant: 'success',
      });
    } catch (err) {
      setDeleteError(getErrorMessage(err));
    } finally {
      setDeleting(false);
    }
  };

  if (projects.length === 0) {
    return (
      <Section title="Data & danger zone" description="Export or permanently delete project data." icon={TriangleAlert} testId="settings-danger" danger>
        <EmptyState
          icon={Database}
          title="No project to manage"
          description="Project export and deletion operate on a single project. Create a project first."
          action={
            <Button asChild variant="secondary" size="sm">
              <Link to="/projects">Go to Projects</Link>
            </Button>
          }
          testId="danger-no-projects"
        />
      </Section>
    );
  }

  const slugMatches = Boolean(project && project.slug) && confirmText.trim() === (project?.slug ?? '');
  const canConfirmDelete = canDelete && slugMatches && !deleting;
  const currentRetention = project?.retention_days;

  return (
    <div className="space-y-4">
      <Section
        title="Project data"
        description="Choose which project to export or delete. Export is available to all members; permanent deletion requires an owner or admin."
        icon={Database}
        testId="settings-danger"
      >
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
          <label className="flex w-full flex-col gap-1.5 text-xs font-medium text-ink sm:max-w-md">
            <span>Project</span>
            <Select
              aria-label="Data project"
              value={project?.id ?? ''}
              onChange={(e) => selectProject(e.target.value)}
              data-testid="danger-project-select"
            >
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
              <Badge tone={project.status === 'archived' ? 'neutral' : 'success'} dot>
                {project.status === 'archived' ? 'Archived' : 'Active'}
              </Badge>
              <span className="font-mono">slug: {project.slug}</span>
              <span aria-hidden="true">·</span>
              <span>Retention: {currentRetention === null || currentRetention === undefined ? 'keep forever' : `${currentRetention} days`}</span>
            </div>
          )}
        </div>

        {project && (
          <>
            {/* Export */}
            <div className="mt-5 rounded-xl border border-line bg-surface-2/40 p-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="flex min-w-0 items-start gap-2.5">
                  <span className="mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-info/25 bg-info-soft text-info">
                    <Download aria-hidden="true" className="h-4 w-4" />
                  </span>
                  <div className="min-w-0">
                    <h3 className="text-xs font-semibold text-ink">Export project data (NDJSON)</h3>
                    <p className="mt-1 max-w-2xl text-2xs leading-relaxed text-muted">
                      Streams one JSON record per line: <code className="font-mono">export_meta</code>, then{' '}
                      <code className="font-mono">trace</code>, <code className="font-mono">run</code>,{' '}
                      <code className="font-mono">thread</code> and <code className="font-mono">feedback</code> records in deterministic
                      order. No password hashes, API-key hashes or session tokens are included. Available to every role, on every tier.
                    </p>
                  </div>
                </div>
                <Button
                  variant="secondary"
                  onClick={() => void handleExport()}
                  loading={exporting}
                  icon={!exporting ? <Download aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
                  data-testid="export-button"
                >
                  {exporting ? 'Preparing export…' : 'Export NDJSON'}
                </Button>
              </div>
              {exportError && (
                <div role="alert" data-testid="export-error" className="mt-3 flex items-start gap-2 rounded-lg border border-danger/35 bg-danger-soft/70 px-3 py-2.5 text-xs leading-relaxed text-danger">
                  <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span className="break-words">{exportError}</span>
                </div>
              )}
              {lastExport && !exportError && (
                <div role="status" data-testid="export-result" className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-success/30 bg-success-soft/50 px-3 py-2.5 text-xs text-success">
                  <CheckCircle2 aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
                  <span>
                    Downloaded <span className="font-mono text-[11px]">{lastExport.filename}</span> ({formatBytes(lastExport.bytes)})
                  </span>
                </div>
              )}
            </div>

            {/* Retention */}
            <div className="mt-3 rounded-xl border border-line bg-surface-2/40 p-4">
              <div className="flex items-start gap-2.5">
                <span className="mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-warning/25 bg-warning-soft text-warning">
                  <TriangleAlert aria-hidden="true" className="h-4 w-4" />
                </span>
                <div className="min-w-0">
                  <h3 className="text-xs font-semibold text-ink">
                    Retention window: {currentRetention === null || currentRetention === undefined ? 'keep forever' : `${currentRetention} days`}
                  </h3>
                  <p className="mt-1 max-w-3xl text-2xs leading-relaxed text-muted">
                    Retention is best-effort maintenance, not a compliance guarantee. The worker periodically deletes traces whose{' '}
                    <code className="font-mono">start_time</code> is older than the cutoff, cascades their runs and feedback, and removes
                    threads with no remaining traces plus old job and batch records. Queued jobs for deleted traces are not required to
                    be cancelled by retention — deletion of project data below does cancel queued ingestion. Change the window per
                    project on the{' '}
                    <Link to="/projects" className="font-medium text-accent hover:underline">
                      Projects
                    </Link>{' '}
                    page (1–3,650 days, or empty for forever).
                  </p>
                </div>
              </div>
            </div>

            {/* Danger zone */}
            <div className="mt-5 overflow-hidden rounded-xl border border-danger/35" data-testid="danger-zone">
              <div className="border-b border-danger/25 bg-danger-soft/30 px-4 py-3">
                <h3 className="flex items-center gap-2 text-xs font-semibold text-danger">
                  <TriangleAlert aria-hidden="true" className="h-4 w-4" />
                  Danger zone — delete all trace data
                </h3>
                <p className="mt-1 max-w-3xl text-2xs leading-relaxed text-muted">
                  Permanently deletes all traces, runs, threads, feedback, ingestion jobs and ingestion batches for{' '}
                  <span className="font-medium text-ink">{project.name}</span>. Queued ingestion is cancelled. The project itself, its
                  API keys, members, organization and settings are <span className="font-medium text-ink">not</span> deleted. This
                  cannot be undone. Export first if you need a copy.
                </p>
              </div>
              <div className="p-4">
                {!canDelete && (
                  <div
                    className="mb-3 flex items-start gap-2.5 rounded-lg border border-line bg-surface-2/50 px-3 py-2.5 text-xs leading-relaxed text-muted"
                    role="note"
                    data-testid="danger-readonly-note"
                  >
                    <Lock aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-faint" />
                    <span>
                      You are signed in as <span className="font-medium text-ink">{roleLabel(role)}</span>. Deleting project data requires an
                      organization <span className="font-medium text-ink">owner</span> or <span className="font-medium text-ink">admin</span>.
                      You can still export a copy above.
                    </span>
                  </div>
                )}
                {deleteError && (
                  <div role="alert" data-testid="delete-data-error" className="mb-3 flex items-start gap-2 rounded-lg border border-danger/35 bg-danger-soft/70 px-3 py-2.5 text-xs leading-relaxed text-danger">
                    <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span className="break-words">{deleteError}</span>
                  </div>
                )}
                {deleteResult && (
                  <div role="status" data-testid="delete-data-result" className="mb-4 rounded-xl border border-success/30 bg-success-soft/40 p-4">
                    <p className="flex items-center gap-2 text-xs font-semibold text-success">
                      <CheckCircle2 aria-hidden="true" className="h-4 w-4" />
                      Project data deleted
                      {deleteResult.deleted_at && (
                        <span className="font-normal text-muted" title={deleteResult.deleted_at}>
                          · {formatDateTime(deleteResult.deleted_at)}
                        </span>
                      )}
                    </p>
                    <div className="mt-3">
                      <DeleteCounts deleted={deleteResult.deleted} />
                    </div>
                    <p className="mt-3 text-2xs leading-relaxed text-muted">
                      API keys, project settings, organization and user accounts were kept. Traces and runs that arrive later are new
                      data; reads now return empty results for this project.
                    </p>
                  </div>
                )}
                <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
                  <Field
                    label={`Type the project slug to confirm: ${project.slug}`}
                    htmlFor="delete-confirm-slug"
                    hint="Exact match, case-sensitive"
                    className="w-full sm:max-w-md"
                  >
                    <Input
                      id="delete-confirm-slug"
                      name="confirm_slug"
                      autoComplete="off"
                      spellCheck={false}
                      placeholder={project.slug}
                      value={confirmText}
                      onChange={(e) => {
                        setConfirmText(e.target.value);
                        setDeleteError(null);
                      }}
                      disabled={!canDelete || deleting}
                      className="font-mono text-xs"
                      data-testid="delete-confirm-input"
                      aria-describedby="delete-confirm-help"
                    />
                  </Field>
                  <Button
                    variant="destructive"
                    onClick={() => void handleDelete()}
                    disabled={!canConfirmDelete}
                    loading={deleting}
                    icon={!deleting ? <Trash2 aria-hidden="true" className="h-3.5 w-3.5" /> : undefined}
                    title={
                      !canDelete
                        ? 'Requires an owner or admin role'
                        : !slugMatches
                          ? `Type “${project.slug}” exactly to enable deletion`
                          : undefined
                    }
                    data-testid="delete-data-button"
                  >
                    {deleting ? 'Deleting project data…' : 'Delete project data permanently'}
                  </Button>
                </div>
                <p id="delete-confirm-help" className="mt-2 text-2xs leading-relaxed text-faint">
                  The button stays disabled until the typed slug matches the project slug exactly. A wrong or missing confirmation is
                  rejected by the API with <code className="font-mono">400 validation_error</code>.
                </p>
              </div>
            </div>
          </>
        )}
      </Section>
    </div>
  );
}

/* ---------------------------------- Page --------------------------------- */

export default function SettingsPage() {
  useDocumentTitle('Settings');
  const [searchParams, setSearchParams] = useSearchParams();
  const { memberships } = useAuth();
  const sectionParam = searchParams.get('section');
  const section: SectionId = isSection(sectionParam) ? sectionParam : 'profile';
  const role = memberships[0]?.role ?? 'member';

  const selectSection = (id: SectionId) => {
    const next = new URLSearchParams(searchParams);
    if (id === 'profile') next.delete('section');
    else next.set('section', id);
    setSearchParams(next, { replace: true });
  };

  return (
    <div>
      <PageHeader
        title="Settings"
        description="Manage your profile and password, organization memberships, console appearance, ingestion details and project data."
        actions={
          <span className="inline-flex items-center gap-2 rounded-xl border border-line bg-surface-2/60 px-3 py-2 text-2xs text-muted">
            <ShieldCheck aria-hidden="true" className="h-3.5 w-3.5 text-accent" />
            Signed in as <span className="font-medium text-ink">{roleLabel(role)}</span>
          </span>
        }
      />

      <div className="grid items-start gap-4 lg:grid-cols-[230px_minmax(0,1fr)]">
        <nav
          aria-label="Settings sections"
          className="panel flex gap-1 overflow-x-auto p-2 lg:sticky lg:top-[72px] lg:flex-col"
          data-testid="settings-nav"
        >
          {SECTIONS.map(({ id, label, hint, icon: Icon }) => {
            const active = section === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => selectSection(id)}
                aria-current={active ? 'page' : undefined}
                data-testid={`settings-nav-${id}`}
                className={cn(
                  'group flex shrink-0 items-center gap-2.5 rounded-lg px-2.5 py-2 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 lg:w-full',
                  active ? 'bg-accent/10 text-ink shadow-[inset_0_0_0_1px_rgb(var(--accent)/0.2)]' : 'text-muted hover:bg-surface-2 hover:text-ink',
                  id === 'danger' && active && 'bg-danger-soft text-danger shadow-[inset_0_0_0_1px_rgb(var(--danger)/0.25)]',
                )}
              >
                <Icon aria-hidden="true" className={cn('h-4 w-4 shrink-0', active ? (id === 'danger' ? 'text-danger' : 'text-accent') : 'text-faint group-hover:text-muted')} />
                <span className="min-w-0">
                  <span className="block whitespace-nowrap text-xs font-medium">{label}</span>
                  <span className="hidden whitespace-nowrap text-[10px] text-faint lg:block">{hint}</span>
                </span>
              </button>
            );
          })}
        </nav>

        <div className="min-w-0">
          {section === 'profile' && <ProfileSection />}
          {section === 'security' && <SecuritySection />}
          {section === 'organization' && <OrganizationSection />}
          {section === 'appearance' && <AppearanceSection />}
          {section === 'platform' && <PlatformSection />}
          {section === 'danger' && <DangerSection />}
        </div>
      </div>
    </div>
  );
}
