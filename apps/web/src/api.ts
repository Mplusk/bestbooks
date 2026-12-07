import type { components, paths } from './generated/http-api';

export type Session = components['schemas']['AccountSession'];
export type Project = components['schemas']['ProjectView'];
export type Book = components['schemas']['BookView'];
export type Scene = {
  id: string;
  project_id: string;
  book_id: string;
  title: string;
  order: number;
  text: string;
  document: import('@tiptap/core').JSONContent | null;
  revision_id: string;
  accepted_revision_id: string | null;
  status: string;
};
export type Revision = components['schemas']['RevisionView'];
export type Fact = {
  id: string;
  subject: string;
  predicate: string;
  value: string;
  source_type: string;
  status: string;
};
export type Check = { id: string; revision_id: string; status: string; coverage: unknown; issues: unknown[] };
export type Provider = {
  id: string;
  provider: 'openai' | 'gemini' | 'gigachat' | 'deepseek' | 'ollama';
  name: string;
  status: string;
  last_success_at: string | null;
  error: string | null;
  enabled: boolean;
  managed?: boolean;
  key_hint?: string | null;
  gigachat_scope?: string | null;
};
export type Model = {
  id: string;
  state: string;
  input_limit: number | null;
  output_limit: number | null;
  methods: string[];
  compatibility?: Record<'generation' | 'embeddings', { state: 'unknown' | 'unsupported'; reason: string }>;
  probes?: Record<string, { result: string; at: number } | string>;
};
export type Fallback = {
  connection_id: string;
  model: string;
  family?: string | null;
  output_limit?: number | null;
  reasons: string[];
};
export type Binding = {
  connection_id: string;
  model: string;
  family?: string | null;
  output_limit?: number | null;
  fallbacks?: Fallback[];
};
export type ModelCatalog = {
  items: Model[];
  next_cursor: number | null;
  is_stale: boolean;
  status: string;
  error: string | null;
  last_success_at: number | null;
  last_attempt_at: number | null;
};
export type Routing = {
  version?: number;
  sources?: Record<string, string>;
  disabled_specialists?: string[];
  preset: string;
  roles: string[];
  bindings: Record<string, Binding>;
  presets: string[];
};
export type Job = {
  project_id?: string;
  scene_id?: string;
  branch_id?: string | null;
  id: string;
  scene_title?: string | null;
  kind: string;
  status: string;
  stage: string;
  completed_steps?: number;
  created_at: string;
  error: string | null;
  next_attempt_at?: string | null;
  preview?: string | null;
  routing_snapshot?: {
    sequence?: string[];
    quality_verifier_method?: string;
    bindings?: Record<string, { model: string; provider?: string; resolved_model?: string | null;
      fallbacks?: { model: string; provider?: string; resolved_model?: string | null }[] }>;
  };
  steps?: {
    stage_index?: number;
    advisory?: boolean;
    fallback_index?: number | null;
    transport?: 'provider' | 'test';
    error?: string | null;
    origin_run_id?: string;
    target_revision_id?: string;
    extraction?: { ids?: string[]; rejected?: unknown[] };
    role: string;
    status: string;
    output?: string | object;
    candidate?: string;
    reason?: string;
    retry_instruction?: string;
    revision_id?: string;
    provider?: string;
    model?: string;
    actual_model?: string | null;
    requested_output_limit?: number;
    response_id?: string | null;
    provider_finish_reason?: string;
    voice_precheck?: { method?: string; observations?: {
      sentence_count?: number; mean_sentence_words?: number | null;
      possible_cliches?: { phrase: string }[]; adjacent_repeated_words?: { text: string }[];
      adjacent_sentence_repetitions?: { word: string }[]; long_sentences?: { words: number }[];
      limitations?: string;
    } };
    usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number;
      prompt_cache_hit_tokens?: number; prompt_cache_miss_tokens?: number;
      prompt_tokens_details?: { cached_tokens?: number };
      completion_tokens_details?: { reasoning_tokens?: number; safety_tokens?: number } };
    quality?: import('./RegressionReport').Quality;
    verification_quality?: import('./RegressionReport').Quality;
    independent_review_method?: string;
    regression?: import('./RegressionReport').Regression;
  }[];
};
let csrf = '';
export function setCsrf(value: string) {
  csrf = value;
}
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public details?: unknown,
  ) {
    super(message);
  }
}
export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  const method = (init.method ?? 'GET').toUpperCase();
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json');
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && csrf) headers.set('X-CSRF-Token', csrf);
  const response = await fetch('/api/v1' + path, { ...init, headers, credentials: 'same-origin' });
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const d = data as {
      detail?: string | { message?: string } | { msg?: string }[];
      message?: string;
    } | null;
    const message =
      typeof d?.detail === 'string'
        ? d.detail
        : Array.isArray(d?.detail)
          ? d.detail
              .map((x) => x.msg)
              .filter(Boolean)
              .join('; ')
          : (d?.detail?.message ?? d?.message ?? `Ошибка сервера (${response.status})`);
    throw new ApiError(response.status, message, data);
  }
  return data as T;
}
export const json = (body: unknown, method = 'POST'): RequestInit => ({ method, body: JSON.stringify(body) });

type JsonMutation = {
  [P in keyof paths]: paths[P] extends { post: { requestBody: { content: { 'application/json': unknown } } } }
    ? P
    : never;
}[keyof paths];
type RequestBody<P extends JsonMutation> = paths[P]['post'] extends {
  requestBody: { content: { 'application/json': infer Body } };
}
  ? Body
  : never;
type SuccessBody<T> = T extends { content: { 'application/json': infer Body } } ? Body : never;
type PostResult<P extends JsonMutation> = SuccessBody<
  paths[P]['post']['responses'][Extract<keyof paths[P]['post']['responses'], 200 | 201 | 202>]
>;

export function postJson<P extends JsonMutation>(path: P, body: RequestBody<P>): Promise<PostResult<P>> {
  return api<PostResult<P>>(path.slice('/api/v1'.length), json(body));
}
export async function allModels(connectionId: string): Promise<ModelCatalog> {
  let offset = 0;
  const items: Model[] = [];
  const seen = new Set<number>();
  let result: ModelCatalog | undefined;
  do {
    if (seen.has(offset)) throw new Error('Каталог вернул повторяющуюся страницу');
    seen.add(offset);
    result = await api<ModelCatalog>(
      `/providers/${encodeURIComponent(connectionId)}/models?limit=200&offset=${offset}`,
    );
    items.push(...result.items);
    if (result.next_cursor === null || result.next_cursor === undefined)
      return { ...result, items, next_cursor: null };
    offset = result.next_cursor;
  } while (seen.size < 100);
  throw new Error('Каталог слишком велик; уточните параметры запроса');
}
