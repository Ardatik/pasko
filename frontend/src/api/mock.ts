import type { Op } from './routes'
import type { Role, Session } from './types'
import { ApiError, type Query, type Payload } from './client'
const store = 'pasko-demo-02',
  active = 'pasko-demo-user'
import { taskFor, taskOp, market } from './demoMarket'
import { demoCatalog } from './demoCatalog'
import { diag } from './demoDiagnosis'
import { create, page, processOp, missing, type Story } from './demoProcess'
type DB = { stories: Story[]; catalog?: Story[]; users: Record<string, { role: Role; hash: string }> }
function fail(status = 409, message = 'Состояние изменилось', code = 'REVISION_CONFLICT'): never {
  throw new ApiError(status, code, message)
}
const hash = async (code: string) =>
  Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(code)))).join(
    '.',
  )
export async function mock(
  op: Op,
  ids: string[],
  data: Payload | undefined,
  q: Query,
  session?: Session,
): Promise<unknown> {
  await new Promise((resolve) => setTimeout(resolve, 35))
  const db: DB = JSON.parse(localStorage.getItem(store) || 'null') ?? { users: {} }
  const uid = sessionStorage.getItem(active) || '',
    user = db.users[uid]
  const save = () => localStorage.setItem(store, JSON.stringify(db))
  const auth = data as { role: Role; access_code: string }
  if (op === 'C3' || op === 'C4') {
    if (user) fail()
    if (op === 'C3') {
      const access_code = crypto.randomUUID(),
        id = crypto.randomUUID(),
        role = auth.role
      db.users[id] = { role, hash: await hash(access_code) }
      save()
      sessionStorage.setItem(active, id)
      return { user_id: id, role, access_code }
    }
    const digest = await hash(auth.access_code),
      id = Object.keys(db.users).find((k) => db.users[k].hash === digest)
    if (!id) fail(401, 'Код не подошёл', 'INVALID_CODE')
    sessionStorage.setItem(active, id)
    return { user_id: id, role: db.users[id].role }
  }
  if (!user || (session && session.user_id !== uid)) fail(401, 'Войдите снова', 'SESSION_REQUIRED')
  const customer = user.role === 'customer'
  if (op === 'C1')
    return {
      role: user.role,
      user_id: uid,
      workspace_id: 'demo',
      actions: customer ? ['list_processes', 'create_process', 'list_tasks'] : ['list_tasks'],
      csrf_token: 'demo',
    }
  if (op === 'C5') {
    sessionStorage.removeItem(active)
    return
  }
  db.stories ??= []
  const own = db.stories.filter((st) => st.owner === uid)
  if (customer && op === 'P1') return page(own.map((st) => st.p))
  if (customer && op === 'P2') {
    const st = create(uid, 'p' + (db.stories.length + 1))
    db.stories.unshift(st)
    save()
    return st.p
  }
  if (customer && op.startsWith('P')) {
    const st = own.find((s) => s.p.process_id === ids[0]) || missing()
    if (op === 'P3' && st.p.diagnosis_id) diag(st, op, ids[0])
    const out = processOp(st, op, ids[1], data)
    save()
    return out
  }
  if (customer && /^(D|A[1-6]$)/.test(op)) {
    const st =
      own.find((s) =>
        op === 'D1'
          ? s.p.process_id === ids[0]
          : op === 'A5'
            ? 'prd' + s.p.diagnosis_id === ids[0]
            : op === 'D5'
              ? s.versions.some((v) => v.version.diagnoses.some((d) => d.diagnosis_id === ids[0]))
              : s.p.diagnosis_id === ids[0],
      ) || missing()
    const out = diag(st, op, ids[0], data)
    save()
    return out
  }
  const published = (customer ? own : db.stories).filter((s) => s.p.task_id)
  if (!customer) {
    // Keep existing publications first and leave their pN/tN sequence untouched.
    if (!db.catalog?.length || db.catalog.some((s) => !s.market?.catalogRating)) {
      db.catalog = demoCatalog(db.catalog)
      save()
    }
    published.push(...db.catalog)
  }
  if (op === 'T1')
    return page(
      published
        .map((s) => taskFor(s, uid))
        .filter((t) => q.scope !== 'participating' || t.participation_status === 'active')
        .map(({ brief, participation_id, notice, actions, ...ref }) => ref),
    )
  const st =
    published.find((s) =>
      op.startsWith('E') && op !== 'E1' && op !== 'E2'
        ? market(s).costs.some((c) => c.current.estimate_id === ids[0])
        : s.p.task_id === ids[0],
    ) || missing()
  const out = taskOp(st, uid, op, ids, data, q)
  save()
  return out
}
