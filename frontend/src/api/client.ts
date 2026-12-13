import { routes, type Op } from './routes'
import type { Responses, Session, Page, Issue } from './types'
export const mode = import.meta.env.VITE_API_MODE
export const demo = mode === 'mock'
export const valid = (id: string) => /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(id)
export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public issues: Issue[] = [],
    public retry = 0,
  ) {
    super(message)
  }
}
export type Payload = Record<string, unknown> | FormData
export type Query = Record<string, string | number>
export type Result<K extends Op> = Responses[K]
export async function request<K extends Op>(
  op: K,
  ids: string[] = [],
  body?: Payload,
  q: Query = {},
  session?: Session,
  key?: string,
): Promise<Result<K>> {
  const [method, template] = routes[op]
  let n = 0
  const path = template.replace(/\{[^}]+\}/g, () => {
    const id = ids[n++]
    if (!id || !valid(id)) throw new ApiError(404, 'NOT_FOUND', 'Неверный адрес')
    return encodeURIComponent(id)
  })
  const query = new URLSearchParams()
  for (const [k, v] of Object.entries(q)) query.set(k, String(v))
  if (demo) {
    const { mock } = await import('./mock')
    return (await mock(op, ids, body, q, session)) as Result<K>
  }
  if (mode !== 'real') throw new ApiError(400, 'MODE', 'Задайте VITE_API_MODE=mock или real')
  const headers: Record<string, string> = {}
  if (op === 'C3') headers['Registration-Key'] = crypto.randomUUID()
  else if (method !== 'GET' && op !== 'C4') {
    if (!key || !session) throw new ApiError(401, 'SESSION_REQUIRED', 'Войдите снова')
    headers['Idempotency-Key'] = key
    headers['X-CSRF-Token'] = session.csrf_token
  }
  const form = body instanceof FormData
  if (body && !form) headers['Content-Type'] = 'application/json'
  const r = await fetch('/api/ui/v1' + path + (query.size ? '?' + query : ''), {
    method,
    credentials: 'include',
    cache: 'no-store',
    redirect: 'error',
    headers,
    body: form ? body : JSON.stringify(body),
    signal: AbortSignal.timeout(15000),
  })
  if (!r.ok) {
    const e = (await r.json().catch(() => null))?.error
    throw new ApiError(
      r.status,
      e?.code,
      e?.message || 'Ошибка сервиса',
      e?.issues,
      Number(r.headers.get('Retry-After')) || 0,
    )
  }
  if (r.status === 204) return undefined as Result<K>
  if (op === 'P7' || op === 'T9') return (await r.text()) as Result<K>
  return r.json()
}
export async function pages<T>(op: Op, ids: string[] = [], q: Query = {}) {
  const list: T[] = []
  let cursor: string | null = null
  const seen = new Set<string>()
  do {
    const page = (await request(op, ids, undefined, cursor ? { ...q, cursor } : q)) as Page<T>
    list.push(...page.items)
    cursor = page.next_cursor
    if (cursor && seen.has(cursor)) throw Error()
    if (cursor) seen.add(cursor)
  } while (cursor)
  return list
}
