/**
 * Small typed fetch wrapper for the OpenSmith HTTP API.
 *
 * - Always talks to the real `/api/v1` HTTP API (proxied by Vite in dev and by
 *   nginx in production). No mock data lives in this module.
 * - Sends cookies (`credentials: 'include'`) and mirrors the readable
 *   `opensmith_csrf` cookie into `X-CSRF-Token` for every unsafe request.
 * - Normalizes the API error envelope into an `ApiError`.
 * - Supports AbortSignal for race-safe React data loading.
 */

export const API_BASE = '/api/v1';
export const CSRF_COOKIE = 'opensmith_csrf';
export const CSRF_HEADER = 'X-CSRF-Token';

const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export type QueryValue = string | number | boolean | null | undefined;
export type QueryParams = Record<string, QueryValue>;

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly fields?: Record<string, string>;
  readonly body?: unknown;

  constructor(status: number, code: string, message: string, fields?: Record<string, string>, body?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.fields = fields;
    this.body = body;
  }

  get isUnauthorized(): boolean {
    return this.status === 401;
  }

  get isForbidden(): boolean {
    return this.status === 403;
  }

  get isNotFound(): boolean {
    return this.status === 404;
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === 'AbortError') ||
    (typeof error === 'object' && error !== null && (error as { name?: string }).name === 'AbortError')
  );
}

export function getCookie(name: string, cookieSource?: string): string | null {
  const source = cookieSource ?? (typeof document !== 'undefined' ? document.cookie : '');
  if (!source) return null;
  const prefix = `${name}=`;
  for (const part of source.split(';')) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      const raw = trimmed.slice(prefix.length);
      try {
        return decodeURIComponent(raw);
      } catch {
        return raw;
      }
    }
  }
  return null;
}

export function getCsrfToken(cookieSource?: string): string | null {
  return getCookie(CSRF_COOKIE, cookieSource);
}

/**
 * Pure helper: returns the CSRF header map for a request method. Only unsafe
 * methods receive the token, and only when the readable CSRF cookie exists.
 * Exported separately so the injection rule can be unit-tested directly.
 */
export function buildCsrfHeaders(method: string, cookieSource?: string): Record<string, string> {
  if (!UNSAFE_METHODS.has(method.toUpperCase())) return {};
  const token = getCsrfToken(cookieSource);
  return token ? { [CSRF_HEADER]: token } : {};
}

export function buildQuery(params?: QueryParams): string {
  if (!params) return '';
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    search.set(key, String(value));
  }
  const qs = search.toString();
  return qs ? `?${qs}` : '';
}

export interface RequestOptions {
  method?: string;
  body?: unknown;
  query?: QueryParams;
  signal?: AbortSignal;
  headers?: Record<string, string>;
  /** Suppress the global 401 handler (used by the login form and session probe). */
  skipAuthHandler?: boolean;
}

type UnauthorizedHandler = (error: ApiError) => void;
let unauthorizedHandler: UnauthorizedHandler | null = null;

/** AuthProvider registers this so a 401 on any page drops the session and routes to /login. */
export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): () => void {
  unauthorizedHandler = handler;
  return () => {
    if (unauthorizedHandler === handler) unauthorizedHandler = null;
  };
}

export function notifyUnauthorized(error: ApiError): void {
  unauthorizedHandler?.(error);
}

function parseErrorEnvelope(
  status: number,
  payload: unknown,
): { code: string; message: string; fields?: Record<string, string> } {
  const fallback = defaultMessageForStatus(status);
  if (payload && typeof payload === 'object') {
    const envelope = (payload as { error?: unknown }).error;
    if (envelope && typeof envelope === 'object') {
      const e = envelope as { code?: unknown; message?: unknown; fields?: unknown };
      const code = typeof e.code === 'string' && e.code ? e.code : `http_${status}`;
      const message = typeof e.message === 'string' && e.message ? e.message : fallback;
      let fields: Record<string, string> | undefined;
      if (e.fields && typeof e.fields === 'object') {
        fields = {};
        for (const [k, v] of Object.entries(e.fields as Record<string, unknown>)) {
          if (typeof v === 'string') fields[k] = v;
        }
      }
      return { code, message, fields };
    }
    if (typeof (payload as { detail?: unknown }).detail === 'string') {
      return {
        code: `http_${status}`,
        message: (payload as { detail: string }).detail,
      };
    }
  }
  if (typeof payload === 'string' && payload.trim() && !payload.trim().startsWith('<')) {
    return { code: `http_${status}`, message: payload.trim().slice(0, 300) };
  }
  return { code: `http_${status}`, message: fallback };
}

function defaultMessageForStatus(status: number): string {
  switch (status) {
    case 0:
      return 'Unable to reach the OpenSmith API. Check your connection and try again.';
    case 400:
      return 'The request was malformed.';
    case 401:
      return 'Your session has expired. Sign in to continue.';
    case 403:
      return 'You do not have permission to perform this action.';
    case 404:
      return 'The requested resource was not found.';
    case 409:
      return 'That action conflicts with the current state.';
    case 413:
      return 'The request payload is too large.';
    case 422:
      return 'Some fields need attention.';
    case 429:
      return 'Too many requests. Wait a moment and try again.';
    case 500:
      return 'The server hit an unexpected error.';
    case 503:
      return 'The service is temporarily unavailable.';
    default:
      return `Request failed with status ${status}.`;
  }
}

async function readBody(response: Response): Promise<unknown> {
  if (response.status === 204 || response.status === 205) return undefined;
  const text = await response.text();
  if (!text) return undefined;
  const contentType = response.headers.get('content-type') ?? '';
  if (contentType.includes('json') || text.trim().startsWith('{') || text.trim().startsWith('[')) {
    try {
      return JSON.parse(text);
    } catch {
      return text;
    }
  }
  return text;
}

export interface RawRequestOptions extends RequestOptions {
  accept?: string;
}

/** Low-level request returning the raw Response (used for blob/NDJSON downloads). */
export async function apiFetchRaw(path: string, options: RawRequestOptions = {}): Promise<Response> {
  const method = (options.method ?? 'GET').toUpperCase();
  const url = `${API_BASE}${path}${buildQuery(options.query)}`;
  const headers: Record<string, string> = {
    Accept: options.accept ?? 'application/json',
    ...buildCsrfHeaders(method),
    ...options.headers,
  };
  const init: RequestInit = {
    method,
    credentials: 'include',
    headers,
    signal: options.signal,
  };
  if (options.body !== undefined && options.body !== null && method !== 'GET' && method !== 'HEAD') {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }

  let response: Response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError(0, 'network_error', defaultMessageForStatus(0));
  }

  if (!response.ok) {
    let payload: unknown;
    try {
      payload = await readBody(response);
    } catch {
      payload = undefined;
    }
    const { code, message, fields } = parseErrorEnvelope(response.status, payload);
    const apiError = new ApiError(response.status, code, message, fields, payload);
    if (response.status === 401 && !options.skipAuthHandler) notifyUnauthorized(apiError);
    throw apiError;
  }

  return response;
}

/** Perform a JSON API request and return the parsed body. */
export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await apiFetchRaw(path, options);
  const payload = await readBody(response);
  return payload as T;
}

export const api = {
  get<T>(path: string, options: Omit<RequestOptions, 'method' | 'body'> = {}): Promise<T> {
    return apiRequest<T>(path, { ...options, method: 'GET' });
  },
  post<T>(path: string, body?: unknown, options: Omit<RequestOptions, 'method' | 'body'> = {}): Promise<T> {
    return apiRequest<T>(path, { ...options, method: 'POST', body: body === undefined ? {} : body });
  },
  patch<T>(path: string, body: unknown, options: Omit<RequestOptions, 'method' | 'body'> = {}): Promise<T> {
    return apiRequest<T>(path, { ...options, method: 'PATCH', body });
  },
  put<T>(path: string, body: unknown, options: Omit<RequestOptions, 'method' | 'body'> = {}): Promise<T> {
    return apiRequest<T>(path, { ...options, method: 'PUT', body });
  },
  delete<T>(path: string, options: Omit<RequestOptions, 'method' | 'body'> = {}): Promise<T> {
    return apiRequest<T>(path, { ...options, method: 'DELETE' });
  },
};

/** Turn any thrown value into a concise, user-safe message. */
export function getErrorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message || 'Something went wrong.';
  return 'Something went wrong.';
}

/** True for errors that are better explained inline than as a toast. */
export function isAuthError(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 401 || error.status === 403);
}

export function parseFilenameFromDisposition(header: string | null, fallback: string): string {
  if (!header) return fallback;
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (utf8?.[1]) {
    try {
      return decodeURIComponent(utf8[1].trim().replace(/^"|"$/g, ''));
    } catch {
      /* fall through */
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  if (plain?.[1]) return plain[1].trim();
  return fallback;
}

/** Authenticated blob download (used by project data export). */
export async function downloadFile(
  path: string,
  fallbackName: string,
  options: { query?: QueryParams; signal?: AbortSignal } = {},
): Promise<{ filename: string; bytes: number }> {
  const response = await apiFetchRaw(path, {
    method: 'GET',
    query: options.query,
    signal: options.signal,
    accept: 'application/x-ndjson, application/json;q=0.9, */*;q=0.5',
  });
  const blob = await response.blob();
  const filename = parseFilenameFromDisposition(response.headers.get('content-disposition'), fallbackName);
  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.rel = 'noopener';
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    // Give the browser a tick to start the download before releasing the blob URL.
    window.setTimeout(() => URL.revokeObjectURL(url), 1500);
  }
  return { filename, bytes: blob.size };
}
