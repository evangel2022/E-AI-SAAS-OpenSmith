import { Link } from 'react-router-dom';
import { ArrowLeft, Compass, LayoutDashboard } from 'lucide-react';
import { useDocumentTitle } from '@/hooks/useDebouncedValue';
import { LogoMark } from '@/components/brand/logo';
import { Button } from '@/components/ui/button';
import { useAuth } from '@/context/auth';

export default function NotFoundPage() {
  useDocumentTitle('Page not found');
  const { user } = useAuth();
  return (
    <div className="flex min-h-[70vh] flex-col items-center justify-center px-4 py-12 text-center" data-testid="not-found-page">
      <div className="mb-5 inline-flex items-center gap-2.5">
        <LogoMark size={30} />
        <span className="font-mono text-2xs uppercase tracking-[0.2em] text-faint">Error 404</span>
      </div>
      <p className="font-mono text-[64px] font-semibold leading-none tracking-[-0.05em] text-transparent [background:linear-gradient(180deg,rgb(var(--ink)),rgb(var(--faint)))] [-webkit-background-clip:text] [background-clip:text]">
        404
      </p>
      <h1 className="mt-4 text-xl font-semibold tracking-[-0.02em] text-ink" data-testid="page-title">
        This trail went cold
      </h1>
      <p className="mt-2 max-w-md text-sm leading-relaxed text-muted">
        We couldn&apos;t find the page you were looking for. It may have been moved, or the trace or thread ID might be
        incorrect for the selected project.
      </p>
      <div className="mt-6 flex flex-wrap items-center justify-center gap-2">
        {user ? (
          <Button asChild variant="primary" icon={<LayoutDashboard aria-hidden="true" className="h-4 w-4" />}>
            <Link to="/">Back to dashboard</Link>
          </Button>
        ) : (
          <Button asChild variant="primary" icon={<ArrowLeft aria-hidden="true" className="h-4 w-4" />}>
            <Link to="/login">Go to sign in</Link>
          </Button>
        )}
        {user && (
          <Button asChild variant="secondary" icon={<Compass aria-hidden="true" className="h-4 w-4" />}>
            <Link to="/traces">Explore traces</Link>
          </Button>
        )}
      </div>
      <p className="mt-8 text-2xs text-faint">
        Tip: traces and threads are scoped to a project — switch the project scope in the sidebar and try again.
      </p>
    </div>
  );
}
