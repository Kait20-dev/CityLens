const base = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');
export const apiUrl = (path: string) => base + path;
export class ApiError extends Error {
  constructor(public status: number, public path: string) {
    super(status === 401 ? 'Требуется вход оператора' : status === 403 ? 'Нет доступа. Проверьте сессию и same-origin proxy' : status === 429 ? 'Слишком много запросов. Повторите позже' : `HTTP ${status}: ${path.split('?')[0]}`);
    this.name = 'ApiError';
  }
}
export async function apiRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const signal = AbortSignal.any([...(init.signal ? [init.signal] : []), AbortSignal.timeout(15000)]);
  const response = await fetch(apiUrl(path), { ...init, signal, credentials: 'same-origin', headers: { Accept: 'application/json', ...init.headers } });
  if (!response.ok) throw new ApiError(response.status, path);
  return response;
}
export async function apiJSON(path: string, init: RequestInit = {}): Promise<unknown> {
  return (await apiRequest(path, init)).json();
}
export function mediaUrl(value: unknown): string | null {
  if (typeof value !== 'string' || !value) return null;
  if (value.startsWith('/') && !value.startsWith('//')) return base ? new URL(value, base).toString() : value;
  try { const url = new URL(value); return ['http:', 'https:'].includes(url.protocol) ? url.toString() : null; } catch { return null; }
}
