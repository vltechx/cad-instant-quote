// Ask for a quote (202 + quote ID), then watch it until it is priced.

import { useMutation, useQuery } from '@tanstack/react-query';
import { apiRequest } from './http';
import { backoffMs, retryTransient } from './polling';
import type { CreateQuoteRequest, CreateQuoteResponse, QuoteResponse } from './types';

interface CreateQuoteVariables {
  request: CreateQuoteRequest;
  /** Made once per click. TanStack's automatic retries reuse it, so a retry can't create a second quote. */
  idempotencyKey: string;
}

export function useCreateQuote() {
  return useMutation({
    mutationFn: ({ request, idempotencyKey }: CreateQuoteVariables) =>
      apiRequest<CreateQuoteResponse>('/v1/quotes', {
        method: 'POST',
        body: request,
        headers: { 'Idempotency-Key': idempotencyKey },
      }),
    retry: retryTransient,
  });
}

/**
 * Polls GET /v1/quotes/{id} with backoff while the quote is processing. This is the fallback:
 * when the WebSocket delivers quote.ready, the query is refreshed at once instead of waiting.
 */
export function useQuote(quoteId: string | null, token: string) {
  return useQuery({
    queryKey: ['quote', quoteId, token],
    queryFn: () => apiRequest<QuoteResponse>(`/v1/quotes/${quoteId}`),
    enabled: quoteId !== null,
    retry: retryTransient,
    refetchInterval: (query) => {
      if (query.state.error || (query.state.data && query.state.data.status !== 'processing')) return false;
      return backoffMs(query.state.dataUpdateCount);
    },
  });
}
