import { http, HttpResponse, type RequestHandler } from 'msw'


const recognitionOptions = {
  layout: { available: true, reason: null, model_name: null, shared: false },
  modes: [
    {
      value: 'mineru_llm',
      label: 'MinerU + LLM',
      available: true,
      reason: null,
      model_name: null,
      shared: false,
    },
  ],
  default_mode: 'mineru_llm',
}

export const handlers: RequestHandler[] = [
  http.get('http://localhost:3000/api/v1/imports/recognition-options', () =>
    HttpResponse.json(recognitionOptions),
  ),
]
