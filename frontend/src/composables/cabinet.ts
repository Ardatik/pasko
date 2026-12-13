import { ref, computed, watch, onScopeDispose } from 'vue'
import { request, ApiError, demo, type Result, type Query, type Payload } from '../api/client'
import type { WriteOp } from '../api/routes'
import type { Session, Role } from '../api/types'
export const unavailable = ref(false)
export const session = ref<Session>(),
  busy = ref(false),
  notice = ref(''),
  checking = ref(false),
  secret = ref(''),
  pending = ref(false),
  epoch = ref(0),
  route = ref(location.hash.slice(1)),
  pause = ref(false)
export const buyer = computed(() => session.value?.role === 'customer'),
  home = computed(() => (buyer.value ? 'chats' : 'tasks'))
export const allowed = (action: string) => session.value?.actions.includes(action)
export function go(path: string) {
  location.hash = path
}
window.addEventListener('hashchange', () => {
  route.value = location.hash.slice(1)
  window.scrollTo(0, 0)
})
function message(e: unknown) {
  if (!(e instanceof ApiError)) return 'Нет ответа от сервера.'
  if (e.status === 429) {
    pause.value = true
    setTimeout(() => (pause.value = false), (e.retry || 15) * 1000)
  }
  const prefix = (
    {
      403: 'Нет доступа',
      404: 'Не найдено или недоступно',
      409: 'Данные изменились. Проверьте свежую версию.',
    } as Record<number, string>
  )[e.status]
  return prefix ? prefix + ' · ' + e.message : e.message
}
function area() {
  return (
    'pasko:' +
    (demo ? 'mock' : 'real') +
    ':' +
    session.value?.workspace_id +
    ':' +
    session.value?.user_id
  )
}
let timer: number | undefined
export async function restore() {
  checking.value = true
  unavailable.value = false
  secret.value = ''
  clearTimeout(timer)
  pending.value = false
  session.value = undefined
  try {
    const u = await request('C1')
    if (
      !['customer', 'executor'].includes(u.role) ||
      !u.user_id ||
      !u.workspace_id ||
      !u.csrf_token ||
      !Array.isArray(u.actions)
    )
      throw Error()
    session.value = u
    pending.value = !!sessionStorage.getItem(area())
    if (pending.value) void reconcile()
  } catch (e) {
    if (!(e instanceof ApiError && e.status === 401)) {
      unavailable.value = true
      notice.value = message(e) + ' Проверьте сессию.'
    }
  } finally {
    checking.value = false
  }
}
export async function auth(role?: Role, access_code?: string) {
  if (busy.value || pause.value) return
  busy.value = true
  notice.value = ''
  try {
    if (role) {
      secret.value = (await request('C3', [], { role })).access_code
    } else {
      await request('C4', [], { access_code })
      await restore()
    }
  } catch (e) {
    if (!(e instanceof ApiError) || e.status >= 500 || e.status === 409) {
      notice.value = role
        ? 'Ответ потерян. Код не восстановить: можно потерять доступ после выхода.'
        : 'Проверяем сессию после обрыва.'
      await restore()
    } else notice.value = message(e)
  } finally {
    busy.value = false
  }
}
export async function reconcile() {
  clearTimeout(timer)
  const scope = area(),
    saved = sessionStorage.getItem(scope)
  if (!saved) return
  const { key, op } = JSON.parse(saved)
  notice.value = 'Проверяем, сохранилось ли действие…'
  pending.value = true
  try {
    const r = await request('C2', [key])
    if (scope !== area()) return
    if (r.state === 'processing') {
      timer = window.setTimeout(reconcile, 2000)
      return
    }
    if (r.state !== 'committed' && r.state !== 'rejected') throw Error()
    sessionStorage.removeItem(scope)
    pending.value = false
    notice.value =
      r.state === 'rejected'
        ? 'Действие отклонено.'
        : op === 'T4'
          ? 'Попытка создана, временный ключ восстановить нельзя.'
          : 'Действие сохранено. Проверьте результат.'
  } catch {
    if (scope !== area()) return
    notice.value = 'Исход пока неизвестен. Не отправляйте повторно.'
  } finally {
    if (scope === area()) epoch.value++
  }
}
export async function command<K extends WriteOp>(
  op: K,
  ids: string[],
  body?: Payload,
  q?: Query,
): Promise<Result<K> | undefined> {
  if (!session.value || busy.value || pending.value || pause.value) return
  busy.value = true
  notice.value = ''
  const scope = area(),
    key = crypto.randomUUID(),
    origin = route.value
  try {
    sessionStorage.setItem(scope, JSON.stringify({ key, op, ids }))
    const result = await request(op, ids, body, q, session.value, key)
    sessionStorage.removeItem(scope)
    if (op === 'C5') {
      notice.value = ''
      session.value = undefined
      go('home')
    } else if (origin === route.value && scope === area()) return result
  } catch (e) {
    if (op === 'C5' || (e instanceof ApiError && e.status === 401)) {
      sessionStorage.removeItem(scope)
      notice.value = 'Проверьте состояние сессии.'
      await restore()
    } else if (!(e instanceof ApiError) || e.status >= 500 || e.code === 'COMMAND_PENDING') {
      await reconcile()
    } else {
      sessionStorage.removeItem(scope)
      notice.value = [message(e), ...e.issues.map((i) => i.message)].join(' ')
      if (e.status === 409 || e.status === 403) epoch.value++
    }
  } finally {
    busy.value = false
  }
}
export function useSnapshot<T>(load: () => Promise<T>, wait: (v: T) => boolean = () => false) {
  const data = ref<T>() as import('vue').Ref<T | undefined>,
    error = ref(''),
    loading = ref(false)
  let seq = 0,
    handle: number | undefined,
    disposed = false,
    stale = 0
  async function refresh() {
    if (disposed) return
    clearTimeout(handle)
    const id = ++seq
    loading.value = true
    error.value = ''
    try {
      const v = await load()
      if (id !== seq) return
      stale = 0
      data.value = v
      if (wait(v)) handle = window.setTimeout(refresh, demo ? 650 : 2000)
    } catch (e) {
      if (id !== seq) return
      if (e instanceof ApiError && e.status === 401) {
        await restore()
        return
      }
      if (
        e instanceof ApiError &&
        ['STALE', 'CURSOR_EXPIRED', 'RESULTS_NOT_READY'].includes(e.code) &&
        stale++ < 2
      ) {
        handle = window.setTimeout(refresh, 600)
      } else error.value = message(e)
      if (
        e instanceof ApiError &&
        ([403, 404].includes(e.status) || e.code === 'STALE' || e.code === 'STATUS')
      )
        data.value = undefined
    } finally {
      if (id === seq) loading.value = false
    }
  }
  watch(epoch, refresh, { immediate: true })
  onScopeDispose(() => {
    disposed = true
    seq++
    clearTimeout(handle)
  })
  return { data, error, loading, refresh }
}
