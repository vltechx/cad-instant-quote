// One place that calls the API: adds the bearer token and a correlation ID, records the call for the
// debug drawer, and turns FastAPI error bodies into readable messages.
// Angular analogy: HttpClient plus an interceptor, written as a plain function.

import { recordCall } from './debugLog';
import { apiBaseUrl, getToken } from './session';

/** An error from the API, with one or more human-readable messages. */
export class ApiError extends Error {
  constructor(
    readonly messages: string[],
    readonly status?: number,
    readonly correlationId?: string,
  ) {
    super(messages.join(' '));
    this.name = 'ApiError';
  }
}

// FastAPI error bodies: 400/404/409 → { detail: "text" }; 422 → { detail: [{ loc, msg }, ...] }.
type ValidationIssue = { loc: (string | number)[]; msg: string };
type ErrorBody = { detail?: string | ValidationIssue[]; message?: string };

/** "quantity: Input should be greater than or equal to 1" (loc is e.g. ["body", "quantity"]). */
function formatIssue(issue: ValidationIssue): string {
  const field = issue.loc.filter((part) => part !== 'body').join('.');
  return field ? `${field}: ${issue.msg}` : issue.msg;
}

export function errorMessages(status: number, body: ErrorBody | null): string[] {
  if (Array.isArray(body?.detail)) return body.detail.map(formatIssue);
  if (typeof body?.detail === 'string') return [body.detail];
  if (body?.message) return [body.message]; // API Gateway's own errors, e.g. 429 throttling
  return [`The API returned HTTP ${status}.`];
}

export function newCorrelationId(): string {
  return crypto.randomUUID().replaceAll('-', '');
}

interface RequestOptions {
  method?: 'GET' | 'POST';
  body?: unknown;
  headers?: Record<string, string>;
}

export async function apiRequest<T>(path: string, { method = 'GET', body, headers = {} }: RequestOptions = {}): Promise<T> {
  const correlationId = newCorrelationId();
  const started = performance.now();
  const log = (status: number | 'network error', echoed?: string | null) =>
    recordCall({ method, path, status, correlationId: echoed ?? correlationId, ms: Math.round(performance.now() - started) });

  const token = getToken();
  let res: Response;
  try {
    res = await fetch(`${apiBaseUrl()}${path}`, {
      method,
      headers: {
        ...(token ? { Authorization: `Bearer ${token}` } : {}), // never in the URL
        'X-Correlation-ID': correlationId,
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        ...headers,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    // fetch only throws when there is no HTTP response at all: server down, wrong URL, or CORS refused.
    log('network error');
    throw new ApiError([`Could not reach the API at ${apiBaseUrl()}. Is it running, and does it allow this origin (CORS)?`]);
  }

  const echoed = res.headers.get('X-Correlation-ID');
  log(res.status, echoed);
  if (!res.ok) {
    const errorBody = (await res.json().catch(() => null)) as ErrorBody | null;
    throw new ApiError(errorMessages(res.status, errorBody), res.status, echoed ?? correlationId);
  }
  return res.json() as Promise<T>;
}
