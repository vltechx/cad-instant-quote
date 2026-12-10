// A tiny store of recent API calls for the debug drawer (method, path, status, correlation ID, time).
// React reads it with useSyncExternalStore. Angular analogy: a service holding a BehaviorSubject.

import { useSyncExternalStore } from 'react';

export interface DebugEntry {
  id: number;
  at: string;
  method: string;
  path: string;
  status: number | 'network error';
  correlationId: string;
  ms: number;
}

const MAX_ENTRIES = 50;
let entries: DebugEntry[] = [];
let nextId = 1;
const listeners = new Set<() => void>();

export function recordCall(entry: Omit<DebugEntry, 'id' | 'at'>): void {
  entries = [{ ...entry, id: nextId++, at: new Date().toLocaleTimeString() }, ...entries].slice(0, MAX_ENTRIES);
  listeners.forEach((notify) => notify());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useDebugLog(): DebugEntry[] {
  return useSyncExternalStore(subscribe, () => entries);
}
