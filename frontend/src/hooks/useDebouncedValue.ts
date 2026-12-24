import * as React from 'react';

/** Returns `value` delayed by `delayMs`; used for search-as-you-type inputs. */
export function useDebouncedValue<T>(value: T, delayMs = 300): T {
  const [debounced, setDebounced] = React.useState(value);

  React.useEffect(() => {
    if (value === debounced) return;
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, delayMs]);

  return debounced;
}

export function useDocumentTitle(title: string | null | undefined): void {
  React.useEffect(() => {
    if (!title) return;
    const previous = document.title;
    document.title = `${title} · OpenSmith`;
    return () => {
      document.title = previous;
    };
  }, [title]);
}
