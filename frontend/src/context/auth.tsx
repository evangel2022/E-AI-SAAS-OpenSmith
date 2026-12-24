import * as React from 'react';
import {
  ApiError,
  api,
  getErrorMessage,
  setUnauthorizedHandler,
} from '@/lib/api';
import { normalizeMe } from '@/lib/normalize';
import type { BootstrapPayload, MeResponse, Membership, Meta, User } from '@/lib/types';
import { useToast } from '@/components/ui/toast';

export type AuthStatus = 'loading' | 'ready' | 'error';

interface AuthContextValue {
  status: AuthStatus;
  user: User | null;
  memberships: Membership[];
  meta: Meta | null;
  bootstrapRequired: boolean;
  error: string | null;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  bootstrap: (payload: BootstrapPayload) => Promise<void>;
  refreshMe: () => Promise<void>;
  retry: () => void;
}

const AuthContext = React.createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const { toast } = useToast();
  const [status, setStatus] = React.useState<AuthStatus>('loading');
  const [user, setUser] = React.useState<User | null>(null);
  const [memberships, setMemberships] = React.useState<Membership[]>([]);
  const [meta, setMeta] = React.useState<Meta | null>(null);
  const [bootstrapRequired, setBootstrapRequired] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [attempt, setAttempt] = React.useState(0);

  const userRef = React.useRef<User | null>(null);
  userRef.current = user;
  const lastExpiryToastRef = React.useRef(0);

  // Drop the session on any 401 from an authenticated request and let the
  // router guard redirect to /login. Toasts are de-duplicated for bursts.
  React.useEffect(() => {
    return setUnauthorizedHandler((err: ApiError) => {
      if (!userRef.current) return;
      userRef.current = null;
      setUser(null);
      setMemberships([]);
      const now = Date.now();
      if (now - lastExpiryToastRef.current > 2500) {
        lastExpiryToastRef.current = now;
        toast({
          title: 'Your session has expired',
          description: err.message || 'Sign in again to continue where you left off.',
          variant: 'info',
        });
      }
    });
  }, [toast]);

  React.useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    (async () => {
      setStatus('loading');
      setError(null);
      try {
        const metaResponse = await api.get<Meta>('/meta', { skipAuthHandler: true, signal: controller.signal });
        if (cancelled) return;
        setMeta(metaResponse);
        setBootstrapRequired(Boolean(metaResponse?.bootstrap_required));
        if (metaResponse?.bootstrap_required) {
          setUser(null);
          setMemberships([]);
          setStatus('ready');
          return;
        }
        try {
          const me = await api.get<MeResponse>('/auth/me', { skipAuthHandler: true, signal: controller.signal });
          if (cancelled) return;
          const normalized = normalizeMe(me);
          setUser(normalized.user);
          setMemberships(normalized.memberships);
        } catch (meError) {
          if (meError instanceof ApiError && meError.status === 401) {
            setUser(null);
            setMemberships([]);
          } else {
            throw meError;
          }
        }
        if (!cancelled) setStatus('ready');
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === 'AbortError')) return;
        setError(getErrorMessage(err));
        setStatus('error');
      }
    })();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [attempt]);

  const login = React.useCallback(async (email: string, password: string) => {
    const response = await api.post<MeResponse>('/auth/login', { email, password }, { skipAuthHandler: true });
    let normalized = normalizeMe(response);
    if (!normalized.user.id) {
      // Defensive: some deployments might return only a status; resolve the session explicitly.
      const me = await api.get<MeResponse>('/auth/me', { skipAuthHandler: true });
      normalized = normalizeMe(me);
    }
    setUser(normalized.user);
    setMemberships(normalized.memberships);
    setBootstrapRequired(false);
    setStatus('ready');
    setError(null);
  }, []);

  const refreshMe = React.useCallback(async () => {
    const me = await api.get<MeResponse>('/auth/me');
    const normalized = normalizeMe(me);
    setUser(normalized.user);
    setMemberships(normalized.memberships);
  }, []);

  const bootstrap = React.useCallback(
    async (payload: BootstrapPayload) => {
      await api.post('/auth/bootstrap', payload, { skipAuthHandler: true });
      await login(payload.email, payload.password);
    },
    [login],
  );

  const logout = React.useCallback(async () => {
    try {
      await api.post('/auth/logout', {}, { skipAuthHandler: true });
    } catch (err) {
      // A dead session is already logged out; network failures surface as a toast
      // but the local session is still cleared below.
      if (!(err instanceof ApiError && err.status === 401)) {
        toast({ title: 'Signed out locally', description: getErrorMessage(err), variant: 'warning' });
      }
    } finally {
      userRef.current = null;
      setUser(null);
      setMemberships([]);
    }
  }, [toast]);

  const retry = React.useCallback(() => setAttempt((n) => n + 1), []);

  const value = React.useMemo<AuthContextValue>(
    () => ({ status, user, memberships, meta, bootstrapRequired, error, login, logout, bootstrap, refreshMe, retry }),
    [status, user, memberships, meta, bootstrapRequired, error, login, logout, bootstrap, refreshMe, retry],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = React.useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
  return ctx;
}
