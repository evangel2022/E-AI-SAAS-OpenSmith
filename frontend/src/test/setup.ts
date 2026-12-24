import '@testing-library/jest-dom/vitest';
import { afterEach, vi } from 'vitest';
import { cleanup, configure } from '@testing-library/react';

// The suite exercises debounced searches and route-synced state. On a busy
// CI/load host the default 1s/5s async utility timeouts can expire while the
// app is still settling; use a longer wait (assertions are unchanged).
configure({ asyncUtilTimeout: 10_000 });

// Node 22+/26 exposes an experimental `localStorage` global that throws unless
// `--localstorage-file` is provided, and it can shadow jsdom's Storage. Install
// a small in-memory Storage so theme/project persistence behaves like a browser.
function createMemoryStorage(): Storage {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    clear() {
      map.clear();
    },
    getItem(key: string) {
      return map.has(key) ? (map.get(key) as string) : null;
    },
    key(index: number) {
      return Array.from(map.keys())[index] ?? null;
    },
    removeItem(key: string) {
      map.delete(key);
    },
    setItem(key: string, value: string) {
      map.set(key, String(value));
    },
  };
}

const memoryStorage = createMemoryStorage();
try {
  Object.defineProperty(window, 'localStorage', { configurable: true, value: memoryStorage });
} catch {
  /* ignore */
}
try {
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: memoryStorage });
} catch {
  /* ignore */
}

afterEach(() => {
  cleanup();
  try {
    window.localStorage.clear();
  } catch {
    /* ignore */
  }
  document.cookie = 'opensmith_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
  vi.unstubAllGlobals();
  vi.useRealTimers();
  document.documentElement.className = 'dark';
  document.documentElement.style.colorScheme = 'dark';
});

// --- Browser APIs that jsdom does not implement ---------------------------
// NOTE: these are plain assignments (not vi.spyOn / vi.stubGlobal), so
// `restoreMocks` / `unstubAllGlobals` between tests cannot remove them.

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  configurable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }),
});

class ResizeObserverMock {
  private callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
  }
  observe(target: Element): void {
    const rect = { width: 720, height: 280, top: 0, left: 0, right: 720, bottom: 280, x: 0, y: 0, toJSON: () => ({}) };
    try {
      this.callback(
        [{ target, contentRect: rect as DOMRectReadOnly, borderBoxSize: [], contentBoxSize: [], devicePixelContentBoxSize: [] } as unknown as ResizeObserverEntry],
        this as unknown as ResizeObserver,
      );
    } catch {
      /* ignore observer callback errors in tests */
    }
  }
  unobserve(): void {}
  disconnect(): void {}
}

Object.defineProperty(globalThis, 'ResizeObserver', {
  writable: true,
  configurable: true,
  value: ResizeObserverMock,
});
Object.defineProperty(window, 'ResizeObserver', {
  writable: true,
  configurable: true,
  value: ResizeObserverMock,
});

Object.defineProperty(window, 'scrollTo', { writable: true, value: vi.fn() });
Element.prototype.scrollIntoView = vi.fn();
Element.prototype.hasPointerCapture = vi.fn(() => false);
Element.prototype.setPointerCapture = vi.fn();
Element.prototype.releasePointerCapture = vi.fn();
HTMLAnchorElement.prototype.click = vi.fn();

Object.defineProperty(navigator, 'clipboard', {
  configurable: true,
  value: {
    writeText: vi.fn().mockResolvedValue(undefined),
    readText: vi.fn().mockResolvedValue(''),
  },
});

if (!URL.createObjectURL) {
  Object.defineProperty(URL, 'createObjectURL', { writable: true, value: vi.fn(() => 'blob:opensmith-test') });
}
if (!URL.revokeObjectURL) {
  Object.defineProperty(URL, 'revokeObjectURL', { writable: true, value: vi.fn() });
}
