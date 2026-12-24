import * as React from 'react';
import { Slot } from '@radix-ui/react-slot';
import { Loader2 } from 'lucide-react';
import { cn } from '@/lib/cn';

type Variant = 'primary' | 'secondary' | 'outline' | 'ghost' | 'danger' | 'destructive' | 'link';
type Size = 'sm' | 'md' | 'lg' | 'icon' | 'icon-sm';

const variantClasses: Record<Variant, string> = {
  primary:
    'bg-accent text-accent-ink font-semibold shadow-[0_1px_0_0_rgb(255_255_255/0.18)_inset,0_8px_20px_-10px_rgb(var(--accent)/0.8)] hover:brightness-110 active:brightness-95',
  secondary:
    'border border-line bg-surface-2 text-ink hover:border-line-strong hover:bg-surface-3',
  outline:
    'border border-line-strong bg-transparent text-ink hover:border-faint/60 hover:bg-surface-2',
  ghost: 'text-muted hover:bg-surface-2 hover:text-ink',
  danger:
    'border border-danger/35 bg-danger-soft text-danger hover:border-danger/55 hover:bg-danger/15',
  destructive: 'bg-[#dc2626] text-white font-semibold hover:bg-[#b91c1c] active:bg-[#991b1b]',
  link: 'text-accent underline-offset-4 hover:underline px-0',
};

const sizeClasses: Record<Size, string> = {
  sm: 'h-8 gap-1.5 rounded-lg px-2.5 text-xs',
  md: 'h-9 gap-2 rounded-lg px-3.5 text-sm',
  lg: 'h-10 gap-2 rounded-xl px-5 text-sm',
  icon: 'h-9 w-9 rounded-lg',
  'icon-sm': 'h-7 w-7 rounded-md',
};

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: Size;
  loading?: boolean;
  asChild?: boolean;
  icon?: React.ReactNode;
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { className, variant = 'secondary', size = 'md', loading = false, asChild = false, icon, children, disabled, type, ...props },
  ref,
) {
  const classes = cn(
    'inline-flex select-none items-center justify-center whitespace-nowrap font-medium transition-all duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 focus-visible:ring-offset-2 focus-visible:ring-offset-canvas',
    'disabled:pointer-events-none disabled:opacity-50',
    variant !== 'link' && 'border border-transparent',
    variant === 'link' && 'min-h-0',
    variantClasses[variant],
    sizeClasses[size],
    className,
  );
  if (asChild) {
    return (
      <Slot ref={ref} className={classes} {...props}>
        {children}
      </Slot>
    );
  }
  return (
    <button
      ref={ref}
      type={type ?? 'button'}
      className={classes}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      {...props}
    >
      {loading ? <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" /> : icon}
      {children}
    </button>
  );
});
