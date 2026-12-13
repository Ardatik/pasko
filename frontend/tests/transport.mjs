import { chromium } from 'playwright';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
const browser = await chromium.launch();
try {
  const p = await browser.newPage(),
    api = '/api/ui/v1',
    url = process.env.REAL_URL || 'http://127.0.0.1:5187/';
  p.setDefaultTimeout(5000);
  const at = (s) => p.getByText(s, { exact: true }).first(),
    click = (s) => at(s).click(),
    see = (s) => at(s).waitFor();
  const errors = [],
    requests = [],
    code = ' ' + randomUUID() + ' ',
    csrf = randomUUID();
  let logged = false,
    writes = 0,
    receipt = 0,
    key,
    items = [],
    failed = true;
  p.on('pageerror', () => errors.push('exception'));
  await p.route('**/api/ui/v1/**', async (route) => {
    const r = route.request(),
      path = new URL(r.url()).pathname.slice(api.length),
      h = r.headers(),
      send = (status, json) => route.fulfill({ status, json }),
      err = (status, code) => send(status, { error: { code, message: 'Тестовый отказ', issues: [] } });
    requests.push(path.split('/')[1]);
    if (path === '/session' && requests.length === 1) return err(503, 'TEMPORARILY_UNAVAILABLE');
    if (path === '/session')
      return logged
        ? send(200, {
            role: 'customer',
            user_id: 'u1',
            workspace_id: 'w1',
            actions: ['list_processes', 'create_process', 'list_tasks'],
            csrf_token: csrf,
          })
        : err(401, 'SESSION_REQUIRED');
    if (path === '/auth/login') {
      logged =
        JSON.stringify(r.postDataJSON()) === JSON.stringify({ access_code: code }) &&
        !h['x-csrf-token'] &&
        !h['idempotency-key'];
      return logged ? send(200, { role: 'customer', user_id: 'u1' }) : err(401, 'INVALID_CODE');
    }
    if (path === '/processes' && r.method() === 'POST') {
      writes++;
      key = h['idempotency-key'];
      if (!key || h['x-csrf-token'] !== csrf || r.postData() !== '{}') errors.push('headers');
      items = [
        {
          process_id: 'p1',
          revision: 1,
          stage: 'interview',
          version_id: null,
          diagnosis_id: null,
          task_id: null,
          title: 'Сохранённый чат',
        },
      ];
      return route.abort('timedout');
    }
    if (path === '/processes') {
      if (failed) {
        failed = false;
        return err(503, 'TEMPORARILY_UNAVAILABLE');
      }
      return send(200, { items, next_cursor: null });
    }
    if (key && path === '/commands/' + key) {
      receipt++;
      if (receipt === 1) return err(404, 'COMMAND_UNKNOWN');
      return send(200, {
        state: 'committed',
        body: {
          ...items[0],
          actions: ['send_message'],
          turn: { status: 'idle', issue: null, message_id: null },
        },
        http_status: 201,
      });
    }
    if (path === '/processes/p1') {
      if (r.method() === 'PATCH') {
        if (r.postDataJSON().base_revision !== 1) errors.push('revision');
        items[0].revision = 2;
        items[0].title = 'Свежая версия';
        return err(409, 'REVISION_CONFLICT');
      }
      return send(200, {
        ...items[0],
        actions: ['rename_process'],
        turn: { status: 'idle', issue: null, message_id: null },
      });
    }
    if (path === '/processes/p1/messages') return send(200, { items: [], next_cursor: null });
    if (path === '/processes/p1/model')
      return send(200, {
        process_id: 'p1',
        revision: items[0].revision,
        model: null,
        readiness: { can_prepare: false, can_calculate: false, can_confirm: false, issues: [] },
      });
    return err(404, 'NOT_FOUND');
  });
  await p.goto(url + '#chats');
  await see('Проверить сессию');
  assert.equal(await at('Войти').count(), 0);
  await click('Проверить сессию');
  await see('Вход в ПасКО');
  assert.deepEqual(requests, ['session', 'session']);
  await p.getByLabel('Код доступа').fill(code);
  await click('Войти');
  await click('Повторить чтение');
  await see('Начните первый диалог.');
  await click('Новый чат');
  await see('Сверить');
  assert(await at('Новый чат').isDisabled());
  await click('Сверить');
  await see('Закрыть');
  await click('Закрыть');
  await click('Сохранённый чат');
  await click('Переименовать');
  await p.getByLabel('Название чата').fill('Мой ввод');
  await click('Сохранить название');
  await see('Свежая версия');
  assert((await p.getByLabel('Название чата').inputValue()) === 'Мой ввод');
  assert.equal(writes, 1);
  assert.equal(receipt, 2);
  assert.deepEqual(errors, []);
  assert(await p.evaluate(() => !localStorage.length && !sessionStorage.length));
  console.log(
    'intercepted real transport: guarded GET, exact C4, 503 retry, timeout → C2 unknown → committed, 409 refresh OK',
  );
} finally {
  await browser.close();
}
