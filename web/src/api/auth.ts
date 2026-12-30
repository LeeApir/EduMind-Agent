export interface Session {
  owner: string;
  csrf: string;
  identifier: string | null;
  guest: boolean;
  expiresAt: string;
  remember: boolean;
  testCourseCatalog: boolean;
}

export interface AccountCredentials {
  identifier: string;
  password: string;
  remember_me: boolean;
}

type FetchLike = typeof fetch;

export class SessionError extends Error {
  constructor(readonly status: number, readonly code = '') {
    super('无法读取账号会话，请重试。');
  }
}

async function send(path: string, init: RequestInit, fetchImpl: FetchLike): Promise<Response> {
  const response = await fetchImpl('/api/auth/' + path, {
    credentials: 'same-origin',
    cache: 'no-store',
    ...init,
  });
  if (!response.ok) {
    const issue = await response.json().catch(() => null);
    throw new SessionError(response.status, typeof issue?.code === 'string' ? issue.code : '');
  }
  return response;
}

async function identity(response: Response): Promise<Session> {
  const data = await response.json();
  if (typeof data?.user?.id !== 'string' || !data.user.id
    || typeof data.csrf_token !== 'string' || !data.csrf_token) throw new SessionError(502);
  return {
    owner: data.user.id,
    csrf: data.csrf_token,
    identifier: typeof data.user.identifier === 'string' ? data.user.identifier : null,
    guest: data.user.is_guest !== false,
    expiresAt: typeof data.expires_at === 'string' ? data.expires_at : '',
    remember: data.remember_me === true,
    testCourseCatalog: data.user.is_guest === false && data.capabilities?.test_course_catalog === true,
  };
}

export async function readSession(signal?: AbortSignal, fetchImpl: FetchLike = fetch): Promise<Session> {
  return identity(await send('session', { signal }, fetchImpl));
}

const pending = new WeakMap<FetchLike, Promise<Session>>();
const authenticated = new WeakSet<FetchLike>();

export function ensureSession(fetchImpl: FetchLike = fetch, startGuest = false): Promise<Session> {
  const current = pending.get(fetchImpl);
  if (current) return current;
  const operation = readSession(undefined, fetchImpl).catch(async failure => {
    if (!(failure instanceof SessionError) || failure.status !== 401
      || (authenticated.has(fetchImpl) && !startGuest)) throw failure;
    try {
      return await identity(await send('guest', { method: 'POST' }, fetchImpl));
    } catch (error) {
      if (error instanceof SessionError && error.status === 409) return readSession(undefined, fetchImpl);
      throw error;
    }
  }).then(session => {
    if (!session.guest) authenticated.add(fetchImpl);
    return session;
  }).finally(() => pending.delete(fetchImpl));
  pending.set(fetchImpl, operation);
  return operation;
}

export async function submitAccount(action: 'login' | 'register', credentials: AccountCredentials) {
  const session = await ensureSession(fetch, true);
  if (!session.guest) throw new SessionError(409, 'SESSION_EXISTS');
  const result = await identity(await send(action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf },
    body: JSON.stringify(credentials),
  }, fetch));
  authenticated.add(fetch);
  return result;
}

export async function logoutAccount(csrf?: string) {
  await send('logout', {
    method: 'POST',
    headers: csrf ? { 'X-CSRF-Token': csrf } : {},
  }, fetch);
  authenticated.delete(fetch);
}
