import { http, HttpResponse, type RequestHandler } from 'msw'


export const handlers: RequestHandler[] = [
  http.get('http://localhost:3000/api/v1/imports/split-options', () => HttpResponse.json({
    default_strategy: 'rule', strategies: [{ value: 'rule', available: true, reason_code: null },
      { value: 'llm', available: false, reason_code: 'LLM_SPLIT_UNAVAILABLE' }], analyzer: null, limits: null,
  })),
]
