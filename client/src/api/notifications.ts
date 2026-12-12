// Live "quote ready" events over a WebSocket, with polling as the fallback.
//
// When an event arrives we don't trust its contents for the price: we just tell TanStack Query
// that the quote is stale, and it refetches GET /v1/quotes/{id} right away. So the WebSocket only
// makes things faster; correctness still comes from the REST call. On AWS (HTTP API, no
// WebSocket yet) the socket fails to connect and the panel simply keeps polling.
// Angular analogy: like a service wrapping a webSocket() subject that triggers a store refresh.

import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { apiBaseUrl } from './session';

export type NotificationState = 'connecting' | 'live' | 'polling only';

interface QuoteEvent {
  type: 'quote.ready' | 'quote.failed';
  event_id: string;
  quote_id: string;
}

const MAX_RETRY_MS = 30_000;

function notificationsUrl(): string {
  return `${apiBaseUrl().replace(/^http/, 'ws')}/v1/notifications`;
}

/** `enabled` is false in cognito mode: the deployed API has no WebSocket, so don't even try. */
export function useQuoteNotifications(token: string, enabled = true): NotificationState {
  const queryClient = useQueryClient();
  const [state, setState] = useState<NotificationState>(enabled ? 'connecting' : 'polling only');

  useEffect(() => {
    if (!enabled) return;
    let socket: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let retryMs = 1000;
    let stopped = false;
    const seen = new Set<string>(); // event IDs: ignore duplicates

    function connect() {
      setState('connecting');
      socket = new WebSocket(notificationsUrl());
      // Browsers can't add an Authorization header to a WebSocket, and tokens never go in URLs,
      // so the token is the first message.
      socket.onopen = () => socket?.send(JSON.stringify({ type: 'auth', token }));
      socket.onmessage = (message) => {
        const event = JSON.parse(String(message.data)) as QuoteEvent | { type: 'subscribed' | 'error' };
        if (event.type === 'subscribed') {
          setState('live');
          retryMs = 1000;
        } else if ((event.type === 'quote.ready' || event.type === 'quote.failed') && !seen.has(event.event_id)) {
          seen.add(event.event_id);
          void queryClient.invalidateQueries({ queryKey: ['quote', event.quote_id] });
        }
      };
      socket.onclose = () => {
        if (stopped) return;
        setState('polling only');
        retryTimer = setTimeout(connect, retryMs);
        retryMs = Math.min(retryMs * 2, MAX_RETRY_MS);
      };
    }

    connect();
    return () => {
      stopped = true;
      clearTimeout(retryTimer);
      socket?.close();
    };
  }, [token, enabled, queryClient]);

  return state;
}
