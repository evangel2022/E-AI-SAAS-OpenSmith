import * as React from 'react';
import { AlertOctagon, RotateCcw } from 'lucide-react';

interface ErrorBoundaryState {
  error: Error | null;
}

/**
 * Top-level error boundary. Rendering failures show a calm recovery screen
 * with the error message and a reload affordance instead of a blank page.
 */
export class ErrorBoundary extends React.Component<{ children: React.ReactNode }, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo): void {
    // Keep diagnostics in the console (never includes API keys or credentials).
    console.error('OpenSmith UI error:', error, info.componentStack);
  }

  private handleReset = () => {
    this.setState({ error: null });
  };

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="flex min-h-screen items-center justify-center px-4 py-12" role="alert" data-testid="error-boundary">
        <div className="panel w-full max-w-lg p-7 text-center shadow-lift">
          <span className="mx-auto mb-4 inline-flex h-12 w-12 items-center justify-center rounded-xl border border-danger/30 bg-danger-soft text-danger">
            <AlertOctagon aria-hidden="true" className="h-6 w-6" />
          </span>
          <h1 className="text-lg font-semibold tracking-[-0.02em] text-ink">Something went wrong in the console</h1>
          <p className="mt-2 text-sm leading-relaxed text-muted">
            An unexpected rendering error interrupted this page. Your data is safe on the server. Try reloading the view.
          </p>
          <pre className="mt-4 max-h-32 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface-2 px-3 py-2 text-left font-mono text-[11px] text-danger">
            {this.state.error.message || 'Unknown error'}
          </pre>
          <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
            <button
              type="button"
              onClick={this.handleReset}
              className="inline-flex h-9 items-center gap-2 rounded-lg border border-line bg-surface-2 px-3.5 text-sm font-medium text-ink transition-colors hover:border-line-strong hover:bg-surface-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
            >
              <RotateCcw aria-hidden="true" className="h-3.5 w-3.5" />
              Try again
            </button>
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="inline-flex h-9 items-center gap-2 rounded-lg bg-accent px-3.5 text-sm font-semibold text-accent-ink transition-colors hover:brightness-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 focus-visible:ring-offset-2 focus-visible:ring-offset-canvas"
            >
              Reload console
            </button>
          </div>
        </div>
      </div>
    );
  }
}
