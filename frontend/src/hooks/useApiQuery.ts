import * as React from 'react';
import { isAbortError } from '@/lib/api';

export interface ApiQueryState<T> {
  data: T | undefined;
  error: Error | null;
  loading: boolean;
  /** True only while the first payload for the current key is being fetched. */
  initialLoading: boolean;
  reload: () => void;
  setData: React.Dispatch<React.SetStateAction<T | undefined>>;
}

/**
 * Race-safe data loading hook.
 *
 * - `key` identifies the request (query string + route params). Changing it
 *   aborts the in-flight request and clears stale data.
 * - `loader` is always read through a ref, so callers can pass an inline
 *   closure without causing refetch loops.
 * - AbortErrors are ignored; real failures land in `error`.
 */
export function useApiQuery<T>(key: string | null, loader: (signal: AbortSignal) => Promise<T>): ApiQueryState<T> {
  const [data, setData] = React.useState<T | undefined>(undefined);
  const [error, setError] = React.useState<Error | null>(null);
  const [loading, setLoading] = React.useState<boolean>(key !== null);
  const [reloadIndex, setReloadIndex] = React.useState(0);
  const loaderRef = React.useRef(loader);
  loaderRef.current = loader;
  const previousKeyRef = React.useRef<string | null>(key);
  const hasDataRef = React.useRef(false);
  hasDataRef.current = data !== undefined;

  React.useEffect(() => {
    if (key === null) {
      previousKeyRef.current = null;
      setLoading(false);
      setError(null);
      setData(undefined);
      return;
    }
    const keyChanged = previousKeyRef.current !== key;
    previousKeyRef.current = key;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    if (keyChanged) {
      setData(undefined);
    }
    loaderRef.current(controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setData(result);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || isAbortError(err)) return;
        setError(err instanceof Error ? err : new Error(String(err)));
        setLoading(false);
      });
    return () => controller.abort();
  }, [key, reloadIndex]);

  const reload = React.useCallback(() => setReloadIndex((n) => n + 1), []);

  return {
    data,
    error,
    loading,
    initialLoading: loading && data === undefined,
    reload,
    setData,
  };
}
