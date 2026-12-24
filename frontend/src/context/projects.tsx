import * as React from 'react';
import { api } from '@/lib/api';
import { normalizeItems, normalizeProject } from '@/lib/normalize';
import type { Project } from '@/lib/types';
import { useAuth } from './auth';

export const PROJECT_STORAGE_KEY = 'opensmith.project';
export const ALL_PROJECTS = 'all';

interface ProjectsContextValue {
  projects: Project[];
  loading: boolean;
  error: Error | null;
  /** Selected project id, or `'all'` to aggregate every accessible project. */
  selectedId: string;
  setSelectedId: (id: string) => void;
  selectedProject: Project | null;
  reload: () => void;
  getProject: (id: string | null | undefined) => Project | null;
}

const ProjectsContext = React.createContext<ProjectsContextValue | null>(null);

function readStoredProject(): string {
  try {
    return window.localStorage.getItem(PROJECT_STORAGE_KEY) || ALL_PROJECTS;
  } catch {
    return ALL_PROJECTS;
  }
}

export function ProjectsProvider({ children }: { children: React.ReactNode }) {
  const { user, bootstrapRequired } = useAuth();
  const [projects, setProjects] = React.useState<Project[]>([]);
  const [loading, setLoading] = React.useState(false);
  const [error, setError] = React.useState<Error | null>(null);
  const [selectedId, setSelectedIdState] = React.useState<string>(() => readStoredProject());
  const [tick, setTick] = React.useState(0);
  const selectedRef = React.useRef(selectedId);
  selectedRef.current = selectedId;

  const setSelectedId = React.useCallback((id: string) => {
    setSelectedIdState(id);
    try {
      window.localStorage.setItem(PROJECT_STORAGE_KEY, id);
    } catch {
      /* ignore */
    }
  }, []);

  const reload = React.useCallback(() => setTick((n) => n + 1), []);

  const userKey = user?.id ?? null;

  React.useEffect(() => {
    if (!userKey || bootstrapRequired) {
      setProjects([]);
      setLoading(false);
      setError(null);
      return;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    api
      .get<unknown>('/projects', { signal: controller.signal })
      .then((raw) => {
        if (controller.signal.aborted) return;
        const items = normalizeItems(raw, 'projects', normalizeProject).filter((p) => p.id);
        setProjects(items);
        // Fall back to "All projects" if the persisted selection vanished
        // (deleted project, different user, or stale localStorage).
        const current = selectedRef.current;
        if (current !== ALL_PROJECTS && !items.some((p) => p.id === current)) {
          setSelectedId(ALL_PROJECTS);
        }
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setError(err instanceof Error ? err : new Error(String(err)));
        setLoading(false);
      });
    return () => controller.abort();
  }, [userKey, bootstrapRequired, tick, setSelectedId]);

  const selectedProject = React.useMemo(
    () => (selectedId === ALL_PROJECTS ? null : projects.find((p) => p.id === selectedId) ?? null),
    [projects, selectedId],
  );

  const getProject = React.useCallback(
    (id: string | null | undefined) => (id ? projects.find((p) => p.id === id) ?? null : null),
    [projects],
  );

  const value = React.useMemo<ProjectsContextValue>(
    () => ({ projects, loading, error, selectedId, setSelectedId, selectedProject, reload, getProject }),
    [projects, loading, error, selectedId, setSelectedId, selectedProject, reload, getProject],
  );

  return <ProjectsContext.Provider value={value}>{children}</ProjectsContext.Provider>;
}

export function useProjects(): ProjectsContextValue {
  const ctx = React.useContext(ProjectsContext);
  if (!ctx) throw new Error('useProjects must be used inside <ProjectsProvider>');
  return ctx;
}
