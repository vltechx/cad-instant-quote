// Shared TanStack Query settings for status polling.

import { ApiError } from './http';

const FIRST_POLL_MS = 500;
const MAX_POLL_MS = 4000;

/** 0.5 s, 0.75 s, 1.1 s, ... up to 4 s: quick at first, gentle if the work takes a while. */
export function backoffMs(pollCount: number): number {
  return Math.min(FIRST_POLL_MS * 1.5 ** pollCount, MAX_POLL_MS);
}

/** Retry network and 5xx errors a couple of times; 4xx answers (404, 409, ...) won't change on retry. */
export function retryTransient(failureCount: number, error: Error): boolean {
  const clientError = error instanceof ApiError && error.status !== undefined && error.status < 500;
  return !clientError && failureCount < 2;
}
