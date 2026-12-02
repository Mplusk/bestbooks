export type Session = { email: string; csrf_token: string };
export type Project = { id: string; title: string; description: string; status: string; created_at: string };
export type Book = { id: string; project_id: string; title: string; description: string; order: number };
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
export type Revision = {
  id: string;
  scene_id: string;
  text: string;
  sha256: string;
  created_at: string;
  source: string;
};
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
  provider: 'openai' | 'gemini';
  name: string;
  status: string;
  last_success_at: string | null;
  error: string | null;
  enabled: boolean;
  managed?: boolean;
};
export type Model = {
  id: string;
  state: string;
  input_limit: number | null;
  output_limit: number | null;
  methods: string[];
  probes?: Record<string, { result: string; at: number }>;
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
  preset: string;
  roles: string[];
  bindings: Record<string, Binding>;
  presets: string[];
};
export type Job = {
  id: string;
  kind: string;
  status: string;
  stage: string;
  created_at: string;
  error: string | null;
  preview?: string | null;
  steps?: { role: string; status: string; output?: string }[];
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
