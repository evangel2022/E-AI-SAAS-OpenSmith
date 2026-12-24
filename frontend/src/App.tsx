import { Navigate, Outlet, Route, Routes, useLocation } from 'react-router-dom';
import { AlertTriangle, RefreshCw } from 'lucide-react';
import { useAuth } from '@/context/auth';
import { ProjectsProvider } from '@/context/projects';
import AppLayout from '@/layout/AppLayout';
import { Logo } from '@/components/brand/logo';
import LoginPage from '@/pages/auth/LoginPage';
import BootstrapPage from '@/pages/auth/BootstrapPage';
import DashboardPage from '@/pages/DashboardPage';
import TracesPage from '@/pages/TracesPage';
import TraceDetailPage from '@/pages/TraceDetailPage';
import ThreadsPage from '@/pages/ThreadsPage';
import ThreadDetailPage from '@/pages/ThreadDetailPage';
import ProjectsPage from '@/pages/ProjectsPage';
import ApiKeysPage from '@/pages/ApiKeysPage';
import SettingsPage from '@/pages/SettingsPage';
import NotFoundPage from '@/pages/NotFoundPage';

function BootSplash() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-5" role="status" aria-live="polite" data-testid="boot-splash">
      <Logo markSize={38} showVersion />
      <div className="flex items-center gap-2 text-xs text-muted">
        <span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-accent" aria-hidden="true" />
        Connecting to your OpenSmith instance…
      </div>
    </div>
  );
}

function BootError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="flex min-h-screen items-center justify-center px-4 py-12" data-testid="boot-error">
      <div className="panel w-full max-w-md p-7 text-center shadow-lift" role="alert">
        <span className="mx-auto mb-4 inline-flex h-11 w-11 items-center justify-center rounded-xl border border-danger/30 bg-danger-soft text-danger">
          <AlertTriangle aria-hidden="true" className="h-5 w-5" />
        </span>
        <div className="mb-4 flex justify-center">
          <Logo markSize={26} />
        </div>
        <h1 className="text-lg font-semibold tracking-[-0.02em] text-ink">Cannot reach the OpenSmith API</h1>
        <p className="mt-2 break-words text-sm leading-relaxed text-muted">
          {message || 'The console could not establish a session with the API. Check that the API container is running and reachable through /api.'}
        </p>
        <button
          type="button"
          onClick={onRetry}
          className="mt-5 inline-flex h-9 items-center gap-2 rounded-lg bg-accent px-4 text-sm font-semibold text-accent-ink transition-colors hover:brightness-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 focus-visible:ring-offset-2 focus-visible:ring-offset-canvas"
        >
          <RefreshCw aria-hidden="true" className="h-3.5 w-3.5" />
          Retry connection
        </button>
        <p className="mt-5 text-2xs leading-relaxed text-faint">
          If you are running locally, confirm the API is listening and that <code className="text-muted">/api/v1/health</code> responds.
        </p>
      </div>
    </div>
  );
}

function RequireAuth() {
  const { user } = useAuth();
  const location = useLocation();
  if (!user) {
    return <Navigate to="/login" replace state={{ from: `${location.pathname}${location.search}` }} />;
  }
  return <Outlet />;
}

function AppRoutes() {
  const { status, user, bootstrapRequired, error, retry } = useAuth();

  if (status === 'loading') return <BootSplash />;
  if (status === 'error') return <BootError message={error ?? ''} onRetry={retry} />;

  if (bootstrapRequired) {
    return (
      <Routes>
        <Route path="/bootstrap" element={<BootstrapPage />} />
        <Route path="*" element={<Navigate to="/bootstrap" replace />} />
      </Routes>
    );
  }

  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/bootstrap" element={<Navigate to={user ? '/' : '/login'} replace />} />
      <Route element={<RequireAuth />}>
        <Route
          element={
            <ProjectsProvider>
              <AppLayout />
            </ProjectsProvider>
          }
        >
          <Route index element={<DashboardPage />} />
          <Route path="traces" element={<TracesPage />} />
          <Route path="traces/:traceId" element={<TraceDetailPage />} />
          <Route path="threads" element={<ThreadsPage />} />
          <Route path="threads/:threadId" element={<ThreadDetailPage />} />
          <Route path="projects" element={<ProjectsPage />} />
          <Route path="api-keys" element={<ApiKeysPage />} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Route>
    </Routes>
  );
}

export default function App() {
  return <AppRoutes />;
}
