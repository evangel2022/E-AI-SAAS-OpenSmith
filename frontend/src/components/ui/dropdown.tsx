import * as React from 'react';
import * as DropdownPrimitive from '@radix-ui/react-dropdown-menu';
import { Check } from 'lucide-react';
import { cn } from '@/lib/cn';

export const DropdownMenu = DropdownPrimitive.Root;
export const DropdownMenuTrigger = DropdownPrimitive.Trigger;
export const DropdownMenuGroup = DropdownPrimitive.Group;

export const DropdownMenuContent = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof DropdownPrimitive.Content>
>(function DropdownMenuContent({ className, sideOffset = 8, align = 'end', ...props }, ref) {
  return (
    <DropdownPrimitive.Portal>
      <DropdownPrimitive.Content
        ref={ref}
        align={align}
        sideOffset={sideOffset}
        className={cn(
          'radix-popper z-[60] min-w-[12rem] overflow-hidden rounded-xl border border-line-strong bg-surface p-1 shadow-lift focus:outline-none',
          className,
        )}
        {...props}
      />
    </DropdownPrimitive.Portal>
  );
});

export const DropdownMenuItem = React.forwardRef<
  HTMLDivElement,
  React.ComponentPropsWithoutRef<typeof DropdownPrimitive.Item> & { destructive?: boolean }
>(function DropdownMenuItem({ className, destructive, ...props }, ref) {
  return (
    <DropdownPrimitive.Item
      ref={ref}
      className={cn(
        'relative flex cursor-pointer select-none items-center gap-2 rounded-lg px-2.5 py-2 text-sm outline-none transition-colors data-[disabled]:pointer-events-none data-[highlighted]:bg-surface-2 data-[disabled]:opacity-50',
        destructive ? 'text-danger data-[highlighted]:bg-danger-soft' : 'text-ink data-[highlighted]:text-ink',
        className,
      )}
      {...props}
    />
  );
});

export function DropdownMenuLabel({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn('px-2.5 pb-1 pt-2 text-2xs font-semibold uppercase tracking-[0.12em] text-faint', className)} {...props} />;
}

export function DropdownMenuSeparator({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return <div role="separator" className={cn('my-1 h-px bg-line', className)} {...props} />;
}

export interface DropdownMenuCheckItemProps extends React.ComponentPropsWithoutRef<typeof DropdownPrimitive.Item> {
  checked?: boolean;
}

export const DropdownMenuCheckItem = React.forwardRef<HTMLDivElement, DropdownMenuCheckItemProps>(
  function DropdownMenuCheckItem({ className, checked, children, ...props }, ref) {
    return (
      <DropdownPrimitive.Item
        ref={ref}
        className={cn(
          'relative flex cursor-pointer select-none items-center gap-2 rounded-lg py-2 pl-8 pr-2.5 text-sm text-ink outline-none transition-colors data-[highlighted]:bg-surface-2',
          className,
        )}
        {...props}
      >
        <span className="absolute left-2.5 flex h-4 w-4 items-center justify-center text-accent">
          {checked && <Check aria-hidden="true" className="h-3.5 w-3.5" />}
        </span>
        {children}
      </DropdownPrimitive.Item>
    );
  },
);
