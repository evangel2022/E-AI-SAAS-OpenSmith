import * as React from 'react';
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom';
import * as DialogPrimitive from '@radix-ui/react-dialog';
import {
  ChevronDown,
  FolderKanban,
  KeyRound,
  LayoutDashboard,
  LogOut,
  Menu,
  MessagesSquare,
  Settings,
  ShieldCheck,
  Waypoints,
  X,
  type LucideIcon,
} from 'lucide-react';
import { cn } from '@/lib/cn';
import { isManagerRole, highestRole, roleLabel } from '@/lib/permissions';
import { useAuth } from '@/context/auth';
import { ALL_PROJECTS, useProjects } from '@/context/projects';
import { useToast } from '@/components/ui/toast';
import { Logo } from '@/components/brand/logo';
import { ThemeToggle } from '@/components/ui/theme-toggle';
import { Button } from '@/components/ui/button';
import { StatusBadge } from '@/components/ui/badge';
import {
  DropdownMenu,
  DropdownMenuCheckItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown';

interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  end?: boolean;
  testId: string;
}

const OBSERVE_NAV: NavItem[] = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard, end: true, testId: 'nav-dashboard' },
  { to: '/traces', label: 'Traces', icon: Waypoints, testId: 'nav-traces' },
  { to: '/threads', label: 'Threads', icon: MessagesSquare, testId: 'nav-threads' },
];

const MANAGE_NAV: NavItem[] = [
  { to: '/projects', label: 'Projects', icon: FolderKanban, testId: 'nav-projects' },
  { to: '/api-keys', label: 'API Keys', icon: KeyRound, testId: 'nav-api-keys' },
  { to: '/settings', label: 'Settings', icon: Settings, testId: 'nav-settings' },
];

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '?';
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

function sectionLabel(pathname: string): string {
  if (pathname === '/') return 'Dashboard';
  if (pathname.startsWith('/traces/')) return 'Trace detail';
  if (pathname.startsWith('/traces')) return 'Trace explorer';
  if (pathname.startsWith('/threads/')) return 'Thread detail';
  if (pathname.startsWith('/threads')) return 'Threads';
  if (pathname.startsWith('/projects')) return 'Projects';
  if (pathname.startsWith('/api-keys')) return 'API Keys';
  if (pathname.startsWith('/settings')) return 'Settings';
  return 'Console';
}

function ProjectSwitcher({ onNavigate }: { onNavigate?: () => void }) {
  const { projects, selectedId, setSelectedId, selectedProject, loading } = useProjects();
  const navigate = useNavigate();
  const currentLabel = selectedProject ? selectedProject.name : 'All projects';

  return (
    <div className="px-3">
      <div className="mb-1.5 flex items-center justify-between px-1">
        <span className="eyebrow">Project scope</span>
        {loading && <span className="text-2xs text-faint">syncing…</span>}
      </div>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            aria-label={`Project scope: ${currentLabel}. Change project`}
            data-testid="project-switcher"
            className="group flex w-full items-center gap-2.5 rounded-xl border border-line bg-surface-2/70 px-2.5 py-2 text-left transition-colors hover:border-line-strong hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 data-[state=open]:border-accent/50"
          >
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-accent/25 bg-accent-soft text-accent">
              <FolderKanban aria-hidden="true" className="h-3.5 w-3.5" />
            </span>
            <span className="min-w-0 flex-1">
              <span className="block truncate text-xs font-medium leading-tight text-ink">{currentLabel}</span>
              <span className="mt-0.5 block truncate font-mono text-[10px] leading-tight text-faint">
                {selectedProject ? selectedProject.slug : `${projects.length} project${projects.length === 1 ? '' : 's'} · aggregated`}
              </span>
            </span>
            <ChevronDown aria-hidden="true" className="h-3.5 w-3.5 shrink-0 text-faint transition-transform group-data-[state=open]:rotate-180" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-[260px]" data-testid="project-menu">
          <DropdownMenuLabel>Switch project scope</DropdownMenuLabel>
          <DropdownMenuCheckItem
            checked={selectedId === ALL_PROJECTS}
            onSelect={() => {
              setSelectedId(ALL_PROJECTS);
              onNavigate?.();
            }}
            data-testid="project-option-all"
          >
            <span className="min-w-0">
              <span className="block text-sm">All projects</span>
              <span className="block text-2xs text-faint">Aggregate readable projects</span>
            </span>
          </DropdownMenuCheckItem>
          {projects.length > 0 && <DropdownMenuSeparator />}
          {projects.map((project) => (
            <DropdownMenuCheckItem
              key={project.id}
              checked={selectedId === project.id}
              onSelect={() => {
                setSelectedId(project.id);
                onNavigate?.();
              }}
              data-testid={`project-option-${project.id}`}
            >
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1.5">
                  <span className="truncate text-sm">{project.name}</span>
                  {project.status === 'archived' && (
                    <span className="shrink-0 rounded border border-line px-1 py-px text-[9px] uppercase tracking-wide text-faint">
                      archived
                    </span>
                  )}
                </span>
                <span className="block truncate font-mono text-2xs text-faint">{project.slug || project.id}</span>
              </span>
            </DropdownMenuCheckItem>
          ))}
          {projects.length === 0 && (
            <div className="px-2.5 py-2 text-2xs text-muted">
              {loading ? 'Loading projects…' : 'No projects are visible to your account yet.'}
            </div>
          )}
          <DropdownMenuSeparator />
          <DropdownMenuItem
            onSelect={() => {
              navigate('/projects');
              onNavigate?.();
            }}
            data-testid="project-menu-manage"
          >
            <FolderKanban aria-hidden="true" className="h-3.5 w-3.5 text-muted" />
            Manage projects
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}

function SidebarContent({ onNavigate, onClose }: { onNavigate?: () => void; onClose?: () => void }) {
  const { meta, memberships, user } = useAuth();
  const { selectedProject } = useProjects();
  const role = highestRole(memberships);
  const orgName = memberships[0]?.organization_name;

  const renderNav = (items: NavItem[]) =>
    items.map(({ to, label, icon: Icon, end, testId }) => (
      <NavLink
        key={to}
        to={to}
        end={end}
        onClick={onNavigate}
        data-testid={testId}
        className={({ isActive }) =>
          cn(
            'group relative flex items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-[13px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
            isActive
              ? 'bg-accent/10 text-ink shadow-[inset_0_0_0_1px_rgb(var(--accent)/0.18)]'
              : 'text-muted hover:bg-surface-2 hover:text-ink',
          )
        }
      >
        {({ isActive }) => (
          <>
            <span
              aria-hidden="true"
              className={cn(
                'absolute -left-3 h-4 w-[2px] rounded-full bg-accent transition-opacity',
                isActive ? 'opacity-100' : 'opacity-0',
              )}
            />
            <Icon aria-hidden="true" className={cn('h-4 w-4 shrink-0', isActive ? 'text-accent' : 'text-faint group-hover:text-muted')} />
            <span>{label}</span>
          </>
        )}
      </NavLink>
    ));

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center justify-between px-4 pb-4 pt-5">
        <Link
          to="/"
          onClick={onNavigate}
          aria-label="OpenSmith dashboard"
          className="rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
        >
          <Logo markSize={28} showVersion />
        </Link>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Close navigation"
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-muted hover:bg-surface-2 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
          >
            <X aria-hidden="true" className="h-4 w-4" />
          </button>
        )}
      </div>

      <ProjectSwitcher onNavigate={onNavigate} />

      <nav aria-label="Primary" className="mt-5 min-h-0 flex-1 overflow-y-auto px-3 pb-4">
        <p className="eyebrow mb-1.5 px-2.5">Observe</p>
        <div className="space-y-0.5">{renderNav(OBSERVE_NAV)}</div>
        <p className="eyebrow mb-1.5 mt-6 px-2.5">Manage</p>
        <div className="space-y-0.5">{renderNav(MANAGE_NAV)}</div>
      </nav>

      <div className="border-t border-line px-4 py-4">
        <div className="rounded-xl border border-line bg-surface-2/50 px-3 py-2.5" data-testid="environment-indicator">
          <div className="flex items-center justify-between gap-2">
            <span className="eyebrow">Environment</span>
            <span className="inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap text-2xs font-medium text-success">
              <span className="h-1.5 w-1.5 animate-pulse-dot rounded-full bg-success" aria-hidden="true" />
              API connected
            </span>
          </div>
          <div className="mt-2 space-y-1 text-2xs leading-relaxed text-muted">
            <p className="flex items-center justify-between gap-2">
              <span>Self-hosted</span>
              <span className="font-mono text-faint">v{meta?.version ?? '0.1.1'}</span>
            </p>
            <p className="flex items-center justify-between gap-2">
              <span>Data format</span>
              <span className="font-mono text-faint">v{meta?.data_format_version ?? '1'}</span>
            </p>
            <p className="flex items-center justify-between gap-2">
              <span>Scope</span>
              <span className="truncate text-right text-ink/80">
                {selectedProject ? selectedProject.name : 'All projects'}
              </span>
            </p>
          </div>
          {selectedProject?.status === 'archived' && (
            <p className="mt-2 flex items-start gap-1.5 rounded-lg bg-warning-soft px-2 py-1.5 text-2xs leading-snug text-warning">
              <StatusBadge status="archived" className="hidden" />
              Archived project — reads are available, ingestion is paused.
            </p>
          )}
        </div>
        <div className="mt-3 flex items-center gap-2 px-1">
          <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line bg-surface-2 text-2xs font-semibold text-muted">
            {initials(user?.name ?? user?.email ?? '')}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-2xs font-medium text-ink">{user?.name}</span>
            <span className="block truncate text-[10px] text-faint">
              {roleLabel(role)} · {orgName ?? 'Organization'}
            </span>
          </span>
          {isManagerRole(role) && (
            <span title="Management role: can manage projects, keys and organization settings">
              <ShieldCheck aria-hidden="true" className="h-3.5 w-3.5 text-accent" />
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

function UserMenu() {
  const { user, memberships, logout } = useAuth();
  const { toast } = useToast();
  const navigate = useNavigate();
  const [loggingOut, setLoggingOut] = React.useState(false);
  const role = highestRole(memberships);

  if (!user) return null;

  const handleLogout = async () => {
    if (loggingOut) return;
    setLoggingOut(true);
    try {
      await logout();
      toast({ title: 'Signed out', description: 'Your session has been ended on this device.', variant: 'info' });
      navigate('/login', { replace: true });
    } finally {
      setLoggingOut(false);
    }
  };

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={`Account menu for ${user.name || user.email}`}
          data-testid="user-menu"
          className="group inline-flex items-center gap-2 rounded-xl border border-transparent px-1.5 py-1 transition-colors hover:border-line hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 data-[state=open]:border-line data-[state=open]:bg-surface-2"
        >
          <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-accent/25 bg-accent-soft text-[11px] font-semibold text-accent">
            {initials(user.name || user.email)}
          </span>
          <span className="hidden min-w-0 text-left sm:block">
            <span className="block max-w-[130px] truncate text-xs font-medium leading-tight text-ink">{user.name}</span>
            <span className="block text-[10px] leading-tight text-faint">{roleLabel(role)}</span>
          </span>
          <ChevronDown aria-hidden="true" className="hidden h-3.5 w-3.5 text-faint sm:block" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-[248px]" data-testid="user-menu-content">
        <div className="px-2.5 pb-2 pt-2">
          <p className="truncate text-sm font-medium text-ink">{user.name}</p>
          <p className="truncate text-xs text-muted">{user.email}</p>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <span className="rounded-full border border-accent/25 bg-accent-soft px-2 py-0.5 text-2xs font-medium text-accent">
              {roleLabel(role)}
            </span>
            {memberships[0]?.organization_name && (
              <span className="truncate rounded-full border border-line bg-surface-2 px-2 py-0.5 text-2xs text-muted">
                {memberships[0].organization_name}
              </span>
            )}
          </div>
        </div>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onSelect={() => navigate('/settings')}
          data-testid="user-menu-settings"
        >
          <Settings aria-hidden="true" className="h-3.5 w-3.5 text-muted" />
          Profile &amp; settings
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          destructive
          disabled={loggingOut}
          onSelect={(event) => {
            event.preventDefault();
            void handleLogout();
          }}
          data-testid="user-menu-logout"
        >
          <LogOut aria-hidden="true" className="h-3.5 w-3.5" />
          {loggingOut ? 'Signing out…' : 'Sign out'}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export default function AppLayout() {
  const [mobileOpen, setMobileOpen] = React.useState(false);
  const location = useLocation();

  React.useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname, location.search]);

  return (
    <div className="flex min-h-screen w-full">
      <a
        href="#main-content"
        className="sr-only z-[120] rounded-lg bg-accent px-3 py-2 text-sm font-semibold text-accent-ink focus:not-sr-only focus:fixed focus:left-3 focus:top-3"
      >
        Skip to content
      </a>

      <aside className="sticky top-0 hidden h-screen w-[252px] shrink-0 border-r border-line bg-surface/55 backdrop-blur-xl lg:block">
        <SidebarContent />
      </aside>

      <DialogPrimitive.Root open={mobileOpen} onOpenChange={setMobileOpen}>
        <DialogPrimitive.Portal>
          <DialogPrimitive.Overlay className="radix-overlay fixed inset-0 z-50 bg-[#02060c]/70 backdrop-blur-[2px] lg:hidden" />
          <DialogPrimitive.Content
            aria-describedby={undefined}
            className="fixed inset-y-0 left-0 z-50 w-[286px] max-w-[86vw] border-r border-line-strong bg-surface shadow-lift focus:outline-none lg:hidden"
            data-testid="mobile-sidebar"
          >
            <DialogPrimitive.Title className="sr-only">Navigation</DialogPrimitive.Title>
            <DialogPrimitive.Description className="sr-only">OpenSmith navigation and project switcher</DialogPrimitive.Description>
            <SidebarContent onNavigate={() => setMobileOpen(false)} onClose={() => setMobileOpen(false)} />
          </DialogPrimitive.Content>
        </DialogPrimitive.Portal>
      </DialogPrimitive.Root>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-40 flex h-14 items-center gap-3 border-b border-line bg-canvas/80 px-4 backdrop-blur-xl sm:px-6 lg:px-8">
          <Button
            variant="ghost"
            size="icon"
            className="lg:hidden"
            aria-label="Open navigation"
            data-testid="mobile-menu-button"
            onClick={() => setMobileOpen(true)}
          >
            <Menu aria-hidden="true" className="h-4 w-4" />
          </Button>
          <Link to="/" className="rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60 lg:hidden" aria-label="OpenSmith dashboard">
            <Logo markSize={24} />
          </Link>
          <div className="hidden min-w-0 items-center gap-2 text-xs lg:flex" aria-label="Breadcrumb">
            <span className="text-faint">Console</span>
            <span aria-hidden="true" className="text-faint/60">
              /
            </span>
            <span className="font-medium text-ink" data-testid="current-section">
              {sectionLabel(location.pathname)}
            </span>
          </div>
          <div className="ml-auto flex items-center gap-1.5">
            <ThemeToggle />
            <span aria-hidden="true" className="mx-1 hidden h-5 w-px bg-line sm:block" />
            <UserMenu />
          </div>
        </header>

        <main id="main-content" className="min-w-0 flex-1">
          <div className="mx-auto w-full max-w-[1440px] px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
