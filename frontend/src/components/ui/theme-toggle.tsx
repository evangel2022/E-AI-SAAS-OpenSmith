import { Moon, Sun } from 'lucide-react';
import { useTheme } from '@/context/theme';
import { cn } from '@/lib/cn';
import { Button } from './button';
import { SimpleTooltip } from './tooltip';

export function ThemeToggle({ className }: { className?: string }) {
  const { theme, toggleTheme } = useTheme();
  const next = theme === 'dark' ? 'light' : 'dark';
  return (
    <SimpleTooltip label={`Switch to ${next} theme`}>
      <Button
        variant="ghost"
        size="icon"
        onClick={toggleTheme}
        aria-label={`Switch to ${next} theme`}
        data-testid="theme-toggle"
        className={cn('text-muted hover:text-ink', className)}
      >
        {theme === 'dark' ? <Sun aria-hidden="true" className="h-4 w-4" /> : <Moon aria-hidden="true" className="h-4 w-4" />}
      </Button>
    </SimpleTooltip>
  );
}
