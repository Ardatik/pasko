import { chromium } from 'playwright';
import assert from 'node:assert/strict';
const browser = await chromium.launch();
try {
  const p = await browser.newPage({ viewport: { width: 390, height: 844 } }),
    errors = [];
  p.on('pageerror', () => errors.push('exception'));
  p.on('console', (m) => {
    if (m.type() === 'error') errors.push('console');
  });
  p.setDefaultTimeout(4500);
  const text = (s) => p.getByText(s, { exact: true }).first(),
    see = (s) => text(s).waitFor(),
    click = (s) =>
      s === 'Отправить' ? p.getByRole('button', { name: s, exact: true }).click() : text(s).click(),
    input = (s, v) => p.getByLabel(s, { exact: true }).first().fill(v),
    fit = async () => assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const url = process.env.URL || 'http://127.0.0.1:5186/';
  await p.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { value: undefined }));
  async function register(role) {
    await click(role);
    await click('Нет кода');
    await see('Продолжить');
    const code = await p.locator('.secret strong').innerText();
    await click('Скопировать код');
    await see('Выделите и скопируйте вручную.');
    await click('Продолжить');
    return code;
  }
  async function login(code) {
    await click('Войти по коду');
    await input('Код доступа', code);
    await click('Войти');
  }
  await p.goto(url + '#task/t1');
  await see('Вход в ПасКО');
  await click('ПасКО');
  await see('Из диалога в задачу.');
  await fit();
  const owner = await register('Я заказчик');
  await see('Новый чат');
  await p.reload();
  await see('Новый чат');
  await click('Выйти');
  await login(owner);
  await see('Новый чат');
  console.log('session OK');
  await click('Новый чат');
  await click('Подставить пример');
  await click('Отправить');
  await click('Посмотреть схему');
  await see('Подтвердить схему');
  await fit();
  await p.getByRole('button', { name: 'Увеличить' }).click();
  await click('Вписать');
  await p.locator('[data-node="Check"]').click();
  await input('Значение факта', '4');
  const clearance = await p.getByLabel('Значение факта').evaluate((field) => {
    const area = field.closest('.facts').getBoundingClientRect();
    const box = field.getBoundingClientRect();
    const style = getComputedStyle(field);
    const ring = parseFloat(style.outlineOffset) + parseFloat(style.outlineWidth);
    return Math.min(box.top - area.top, area.bottom - box.bottom) - ring;
  });
  assert(clearance >= 0, `Fact focus clipped by ${-clearance}px`);
  await click('Сохранить факт');
  await see('Схема · v4');
  await click('Чат');
  await input('Сообщение', 'Добавьте сверку.');
  await click('Отправить');
  await click('Отклонить замену');
  await text('Отклонить замену').waitFor({ state: 'hidden' });
  await click('История версий');
  await p.waitForURL('**/#versions/p1');
  await click('Версия v3');
  await see('Только чтение');
  assert.equal(await text('Подтвердить схему').count(), 0);
  await fit();
  console.log('390 archive OK');
  assert.deepEqual(errors, []);
  console.log('OK');
} finally {
  await browser.close();
}
