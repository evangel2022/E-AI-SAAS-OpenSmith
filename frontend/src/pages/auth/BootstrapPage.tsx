import * as React from 'react';
import { Navigate, useNavigate } from 'react-router-dom';
import { AlertCircle, CheckCircle2, ShieldCheck, Sparkles } from 'lucide-react';
import { ApiError, getErrorMessage } from '@/lib/api';
import { useAuth } from '@/context/auth';
import { useToast } from '@/components/ui/toast';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { AuthLayout } from './AuthLayout';
import { Button } from '@/components/ui/button';
import { Field, Input } from '@/components/ui/input';
import { PasswordInput } from '@/components/ui/password-input';

const PASSWORD_MIN = 10;

interface BootstrapErrors {
  name?: string;
  email?: string;
  organization_name?: string;
  password?: string;
  confirm?: string;
}

export default function BootstrapPage() {
  useDocumentTitle('Set up OpenSmith');
  const { bootstrap, bootstrapRequired, user } = useAuth();
  const { toast } = useToast();
  const navigate = useNavigate();

  const [name, setName] = React.useState('');
  const [email, setEmail] = React.useState('');
  const [orgName, setOrgName] = React.useState('');
  const [password, setPassword] = React.useState('');
  const [confirm, setConfirm] = React.useState('');
  const [errors, setErrors] = React.useState<BootstrapErrors>({});
  const [formError, setFormError] = React.useState<string | null>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const [completedElsewhere, setCompletedElsewhere] = React.useState(false);
  const mountedRef = React.useRef(true);
  React.useEffect(
    () => () => {
      mountedRef.current = false;
    },
    [],
  );

  if (!bootstrapRequired && user) return <Navigate to="/" replace />;
  if (!bootstrapRequired && !user) return <Navigate to="/login" replace />;

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const next: BootstrapErrors = {};
    if (!name.trim()) next.name = 'Enter your name.';
    if (!email.trim()) next.email = 'Enter your email address.';
    else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) next.email = 'Enter a valid email address.';
    if (!orgName.trim()) next.organization_name = 'Enter an organization name.';
    if (!password) next.password = 'Choose a password.';
    else if (password.length < PASSWORD_MIN) next.password = `Use at least ${PASSWORD_MIN} characters.`;
    else if (password.length > 200) next.password = 'Use 200 characters or fewer.';
    if (confirm !== password) next.confirm = 'Passwords do not match.';
    setErrors(next);
    setFormError(null);
    if (Object.keys(next).length > 0) return;

    setSubmitting(true);
    const payload = {
      name: name.trim(),
      email: email.trim(),
      organization_name: orgName.trim(),
      password,
    };
    try {
      await bootstrap(payload);
      toast({
        title: 'OpenSmith is ready',
        description: 'You are signed in as the instance administrator and organization owner.',
        variant: 'success',
      });
      if (mountedRef.current) navigate('/', { replace: true });
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.status === 409) {
        setCompletedElsewhere(true);
        setFormError('This instance has already been initialized. Sign in with the administrator account instead.');
      } else {
        if (err instanceof ApiError && err.fields) {
          setErrors({
            name: err.fields.name,
            email: err.fields.email,
            organization_name: err.fields.organization_name ?? err.fields.organization,
            password: err.fields.password,
          });
        }
        setFormError(getErrorMessage(err));
      }
      setSubmitting(false);
    }
  };

  return (
    <AuthLayout
      wide
      title="Initialize your OpenSmith instance"
      description="Create the first administrator, organization, and default workspace. This screen is only available before the first account exists."
      footer={
        <span>
          After setup you&apos;ll be signed in automatically. Additional users can be created by an instance administrator.
        </span>
      }
    >
      {formError && (
        <div
          role="alert"
          data-testid="bootstrap-error"
          className="mb-4 flex items-start gap-2.5 rounded-xl border border-danger/35 bg-danger-soft/70 px-3.5 py-3 text-xs leading-relaxed text-danger"
        >
          <AlertCircle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
          <div className="min-w-0 break-words">
            <p>{formError}</p>
            {completedElsewhere && (
              <button
                type="button"
                onClick={() => navigate('/login', { replace: true })}
                className="mt-1.5 font-medium underline underline-offset-2 hover:no-underline"
              >
                Go to sign in
              </button>
            )}
          </div>
        </div>
      )}

      <div className="mb-5 flex items-start gap-2.5 rounded-xl border border-accent/25 bg-accent-soft/60 px-3.5 py-3">
        <ShieldCheck aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-accent" />
        <p className="text-xs leading-relaxed text-muted">
          This creates the <span className="font-medium text-ink">instance administrator</span> and the{' '}
          <span className="font-medium text-ink">organization owner</span> role. Use a real work email and a password of at
          least {PASSWORD_MIN} characters.
        </p>
      </div>

      <form onSubmit={handleSubmit} noValidate className="space-y-4" data-testid="bootstrap-form" aria-label="Initialize OpenSmith">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Your name" htmlFor="bootstrap-name" error={errors.name}>
            <Input
              id="bootstrap-name"
              name="name"
              autoComplete="name"
              placeholder="Ada Lovelace"
              autoFocus
              value={name}
              onChange={(e) => setName(e.target.value)}
              invalid={Boolean(errors.name)}
              aria-describedby={errors.name ? 'bootstrap-name-error' : undefined}
              disabled={submitting}
              data-testid="bootstrap-name"
            />
          </Field>
          <Field label="Organization name" htmlFor="bootstrap-org" error={errors.organization_name}>
            <Input
              id="bootstrap-org"
              name="organization_name"
              autoComplete="organization"
              placeholder="Acme Labs"
              value={orgName}
              onChange={(e) => setOrgName(e.target.value)}
              invalid={Boolean(errors.organization_name)}
              aria-describedby={errors.organization_name ? 'bootstrap-org-error' : undefined}
              disabled={submitting}
              data-testid="bootstrap-org"
            />
          </Field>
        </div>
        <Field label="Work email" htmlFor="bootstrap-email" error={errors.email}>
          <Input
            id="bootstrap-email"
            name="email"
            type="email"
            inputMode="email"
            autoComplete="email"
            placeholder="admin@company.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            invalid={Boolean(errors.email)}
            aria-describedby={errors.email ? 'bootstrap-email-error' : undefined}
            disabled={submitting}
            data-testid="bootstrap-email"
          />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Password" htmlFor="bootstrap-password" error={errors.password} hint={`${PASSWORD_MIN}–200 characters`}>
            <PasswordInput
              id="bootstrap-password"
              name="password"
              autoComplete="new-password"
              placeholder="At least 10 characters"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              invalid={Boolean(errors.password)}
              aria-describedby={errors.password ? 'bootstrap-password-error' : undefined}
              disabled={submitting}
              data-testid="bootstrap-password"
            />
          </Field>
          <Field label="Confirm password" htmlFor="bootstrap-confirm" error={errors.confirm}>
            <PasswordInput
              id="bootstrap-confirm"
              name="confirm_password"
              autoComplete="new-password"
              placeholder="Repeat your password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              invalid={Boolean(errors.confirm)}
              aria-describedby={errors.confirm ? 'bootstrap-confirm-error' : undefined}
              disabled={submitting}
              data-testid="bootstrap-confirm-password"
            />
          </Field>
        </div>
        <Button
          type="submit"
          variant="primary"
          size="lg"
          className="mt-1 w-full"
          loading={submitting}
          icon={!submitting ? <Sparkles aria-hidden="true" className="h-4 w-4" /> : undefined}
          data-testid="bootstrap-submit"
        >
          {submitting ? 'Setting up your instance…' : 'Initialize OpenSmith'}
        </Button>
      </form>
      <ul className="mt-5 space-y-1.5 border-t border-line pt-4 text-xs text-muted">
        {[
          'A default workspace is created for you — create your first project after signing in.',
          'You can invite or create more users after signing in.',
          'API keys are only shown once, at creation time.',
        ].map((line) => (
          <li key={line} className="flex items-start gap-2">
            <CheckCircle2 aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent" />
            <span>{line}</span>
          </li>
        ))}
      </ul>
    </AuthLayout>
  );
}
