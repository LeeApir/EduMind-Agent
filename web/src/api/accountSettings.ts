export const purposes = {
  classroom: '课堂生成', handout: '课程讲义', basic_quiz: '基础测验',
  explanation: 'AI 讲解', variant: '单题加练', personalized: '个性化练习', evaluation: 'AI 学习评价',
} as const;
export type Purpose = keyof typeof purposes;
export const inherited = () => Object.fromEntries(Object.keys(purposes).map(key => [key, null])) as Record<Purpose, string | null>;
export const providerTimeout = { defaultMs: 10_000, minMs: 1_000, maxMs: 120_000 } as const;
export type Provider = {
  id: string; display_name: string; base_url: string; provider_type: string;
  protocol: string; timeout_ms: number; credential_state: string; config_version: number;
};
export type Model = {
  id: string; provider_id: string; model_id: string; display_name: string;
  context_limit: number | null; output_limit: number | null; capability_preferences: Record<string, boolean>;
};
export type Routing = {
  default_model_id: string | null; overrides: Record<Purpose, string | null>;
  effective?: Partial<Record<Purpose, { state: string }>>;
};
export type General = { home_view: 'recent' | 'shared' | null; locale: string | null };
export type Limit = { currency: string; reminder_amount_micros: number | null };
export type Budget = { paused: boolean; limits: Limit[] };
export type DispatchScope = {
  purpose: Purpose; state: string; scope_id?: string; base_url: string; model_id: string;
  data_categories: string[];
};
export type Permission = {
  id: string;
  state: 'active' | 'stale' | 'revoked';
  purposes: Purpose[];
  disabled_purposes: Purpose[];
  stale_purposes?: Purpose[];
};
export type TokenTotals = {
  total_calls: number; prompt_tokens: number; completion_tokens: number;
  total_tokens: number; estimated_calls: number;
};
export type Usage = {
  month: string; time_zone: string; totals: TokenTotals;
  models: (TokenTotals & { provider_id: string; model_id: string })[];
  courses: (TokenTotals & { course_id: string; title: string; purpose: Purpose })[];
  days: { date: string; total_tokens: number; total_calls: number }[];
  estimates: { currency: string; estimated_cost_micros: number }[];
  unpriced_calls: number;
};
export type Probe = { operation_id: string; state: string; cost_state?: string };
export type Resource<T> = { data: T; etag: string | null };

export class SettingsError extends Error {
  constructor(readonly status: number, readonly code: string) { super(code); }
}
export async function settingsRequest<T>(path: string, options: {
  method?: string; csrf?: string; etag?: string | null; body?: unknown; signal?: AbortSignal;
} = {}): Promise<Resource<T>> {
  const method = options.method ?? 'GET';
  const headers = new Headers();
  if (method !== 'GET') {
    if (!options.csrf) throw new SettingsError(401, 'UNAUTHORIZED');
    headers.set('X-CSRF-Token', options.csrf);
  }
  if (options.etag) headers.set('If-Match', options.etag);
  if (options.body !== undefined) headers.set('Content-Type', 'application/json');
  const response = await fetch('/api/settings' + path, {
    method, headers, credentials: 'same-origin', cache: 'no-store', signal: options.signal,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  const data = response.status === 204 ? undefined : await response.json().catch(() => undefined);
  if (!response.ok) throw new SettingsError(response.status, typeof data?.code === 'string' ? data.code : '');
  if (response.status !== 204 && (!data || typeof data !== 'object')) throw new SettingsError(502, 'INVALID_RESPONSE');
  return { data, etag: response.headers.get('ETag') };
}
