import * as React from 'react';
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { AlertCircle, ArrowRight, LogIn } from 'lucide-react';
import { ApiError, getErrorMessage } from '@/lib/api';
import { useAuth } from '@/context/auth';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { AuthLayout } from './AuthLayout';
import { Button } from '@/components/ui/button';
import { Field, Input } from '@/components/ui/input';
import { PasswordInput } from '@/components/ui/password-input';

interface LocationState {
  from?: string;
  email?: string;
  notice?: string;
}

function safeRedirect(from: string | undefined): string {
  if (!from || !from.startsWith('/') || from.startsWith('//')) return '/';
  if (from === '/login' || from === '/bootstrap') return '/';
  return from;
}

export default function LoginPage() {
  useDocumentTitle('Sign in');
  const { login, user, bootstrapRequired } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const state = (location.state ?? {}) as LocationState;

  const [email, setEmail] = React.useState(state.email ?? '');
  const [password, setPassword] = React.useState('');
  const [errors, setErrors] = React.useState<{ email?: string; password?: string }>({});
  const [formError, setFormError] = React.useState<string | null>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const mountedRef = React.useRef(true);
  React.useEffect(
    () => () => {
      mountedRef.current = false;
    },
    [],
  );

  if (user) return <Navigate to={safeRedirect(state.from)} replace />;
  if (bootstrapRequired) return <Navigate to="/bootstrap" replace />;

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const nextErrors: { email?: string; password?: string } = {};
    const trimmedEmail = email.trim();
    if (!trimmedEmail) nextErrors.email = 'Enter your email address.';
    else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) nextErrors.email = 'Enter a valid email address.';
    if (!password) nextErrors.password = 'Enter your password.';
    setErrors(nextErrors);
    setFormError(null);
    if (Object.keys(nextErrors).length > 0) return;

    setSubmitting(true);
    try {
      await login(trimmedEmail, password);
      if (mountedRef.current) {
        navigate(safeRedirect(state.from), { replace: true });
      }
    } catch (err) {
      if (!mountedRef.current) return;
      if (err instanceof ApiError && err.fields) {
        setErrors({ email: err.fields.email, password: err.fields.password });
      }
      let message = getErrorMessage(err);
      if (err instanceof ApiError && err.status === 401) {
        message = 'Incorrect email or password. Check your credentials and try again.';
      } else if (err instanceof ApiError && err.status === 429) {
        message = 'Too many sign-in attempts. Wait a moment before trying again.';
      } else if (err instanceof ApiError && err.status === 0) {
        message = 'Cannot reach the OpenSmith API. Make sure the backend is running, then try again.';
      }
      setFormError(message);
      setSubmitting(false);
    }
  };

  return (
    <AuthLayout
      title="Welcome back"
      description="Sign in to inspect traces, runs, and spend across your projects."
      footer={
        <span>
          Trouble signing in? Ask an organization owner or admin to check your membership. Passwords must be 10–200
          characters.
        </span>
      }
    >
      {state.notice && !formError && (
        <div className="mb-4 rounded-xl border border-accent/30 bg-accent-soft px-3.5 py-2.5 text-xs leading-relaxed text-accent" role="status">
          {state.notice}
        </div>
      )}
      {formError && (
        <div
          role="alert"
          data-testid="login-error"
          className="mb-4 flex items-start gap-2.5 rounded-xl border border-danger/35 bg-danger-soft/70 px-3.5 py-3 text-xs leading-relaxed text-danger"
        >
          <AlertCircle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
          <span className="break-words">{formError}</span>
        </div>
      )}
      <form onSubmit={handleSubmit} noValidate className="space-y-4" data-testid="login-form" aria-label="Sign in">
        <Field label="Email address" htmlFor="login-email" error={errors.email}>
          <Input
            id="login-email"
            name="email"
            type="email"
            inputMode="email"
            autoComplete="username"
            autoFocus
            placeholder="you@company.com"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            invalid={Boolean(errors.email)}
            aria-describedby={errors.email ? 'login-email-error' : undefined}
            disabled={submitting}
            data-testid="login-email"
          />
        </Field>
        <Field label="Password" htmlFor="login-password" error={errors.password}>
          <PasswordInput
            id="login-password"
            name="password"
            autoComplete="current-password"
            placeholder="Enter your password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            invalid={Boolean(errors.password)}
            aria-describedby={errors.password ? 'login-password-error' : undefined}
            disabled={submitting}
            data-testid="login-password"
          />
        </Field>
        <Button
          type="submit"
          variant="primary"
          size="lg"
          className="mt-1 w-full"
          loading={submitting}
          icon={!submitting ? <LogIn aria-hidden="true" className="h-4 w-4" /> : undefined}
          data-testid="login-submit"
        >
          {submitting ? 'Signing in…' : 'Sign in'}
        </Button>
      </form>
      <div className="mt-5 flex items-center justify-between gap-3 border-t border-line pt-4 text-xs text-muted">
        <span>New to this instance?</span>
        {bootstrapRequired ? (
          <Link to="/bootstrap" className="inline-flex items-center gap-1 font-medium text-accent hover:underline">
            Set up OpenSmith <ArrowRight aria-hidden="true" className="h-3 w-3" />
          </Link>
        ) : (
          <span className="text-faint">Ask your administrator for an invite.</span>
        )}
      </div>
    </AuthLayout>
  );
}
