import * as React from 'react';
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from 'lucide-react';
import { cn } from '@/lib/cn';

export type ToastVariant = 'success' | 'error' | 'info' | 'warning';

export interface ToastOptions {
  title: string;
  description?: string;
  variant?: ToastVariant;
  duration?: number;
}

interface ToastItem extends Required<Pick<ToastOptions, 'title' | 'variant'>> {
  id: number;
  description?: string;
}

interface ToastContextValue {
  toast: (options: ToastOptions) => number;
  dismiss: (id: number) => void;
}

const ToastContext = React.createContext<ToastContextValue | null>(null);

const variantIcon: Record<ToastVariant, React.ReactNode> = {
  success: <CheckCircle2 aria-hidden="true" className="h-4 w-4 text-success" />,
  error: <XCircle aria-hidden="true" className="h-4 w-4 text-danger" />,
  warning: <AlertTriangle aria-hidden="true" className="h-4 w-4 text-warning" />,
  info: <Info aria-hidden="true" className="h-4 w-4 text-info" />,
};

const variantBar: Record<ToastVariant, string> = {
  success: 'bg-success',
  error: 'bg-danger',
  warning: 'bg-warning',
  info: 'bg-info',
};

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [toasts, setToasts] = React.useState<ToastItem[]>([]);
  const idRef = React.useRef(0);
  const timers = React.useRef(new Map<number, number>());

  const dismiss = React.useCallback((id: number) => {
    const timer = timers.current.get(id);
    if (timer) {
      window.clearTimeout(timer);
      timers.current.delete(id);
    }
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const toast = React.useCallback(
    (options: ToastOptions) => {
      const id = ++idRef.current;
      const variant = options.variant ?? 'info';
      const item: ToastItem = { id, title: options.title, description: options.description, variant };
      setToasts((prev) => [...prev.slice(-3), item]);
      const duration = options.duration ?? (variant === 'error' ? 7000 : 4500);
      if (duration > 0) {
        const timer = window.setTimeout(() => dismiss(id), duration);
        timers.current.set(id, timer);
      }
      return id;
    },
    [dismiss],
  );

  React.useEffect(() => {
    const map = timers.current;
    return () => {
      for (const timer of map.values()) window.clearTimeout(timer);
      map.clear();
    };
  }, []);

  const value = React.useMemo(() => ({ toast, dismiss }), [toast, dismiss]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        aria-atomic="false"
        className="pointer-events-none fixed bottom-4 right-4 z-[100] flex w-[min(24rem,calc(100vw-2rem))] flex-col gap-2"
        data-testid="toast-viewport"
      >
        {toasts.map((t) => (
          <div
            key={t.id}
            role={t.variant === 'error' ? 'alert' : 'status'}
            data-testid="toast"
            data-variant={t.variant}
            className="pointer-events-auto relative flex animate-slide-up items-start gap-3 overflow-hidden rounded-xl border border-line-strong bg-surface-2/95 p-3.5 pr-9 shadow-lift backdrop-blur-md"
          >
            <span aria-hidden="true" className={cn('absolute inset-y-0 left-0 w-[3px]', variantBar[t.variant])} />
            <span className="mt-0.5 shrink-0">{variantIcon[t.variant]}</span>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium leading-snug text-ink">{t.title}</p>
              {t.description && <p className="mt-0.5 break-words text-xs leading-relaxed text-muted">{t.description}</p>}
            </div>
            <button
              type="button"
              aria-label="Dismiss notification"
              onClick={() => dismiss(t.id)}
              className="absolute right-2 top-2 inline-flex h-6 w-6 items-center justify-center rounded-md text-faint transition-colors hover:bg-surface-3 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
            >
              <X aria-hidden="true" className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = React.useContext(ToastContext);
  if (!ctx) throw new Error('useToast must be used inside <ToastProvider>');
  return ctx;
}
