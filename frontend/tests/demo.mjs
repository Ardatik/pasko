import { chromium } from 'playwright';
import assert from 'node:assert/strict';
const browser = await chromium.launch();
try {
  const mobile = process.env.MOBILE === 'yes';
  const p = await browser.newPage({
      viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 900 },
    }),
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
  const msg = p.getByLabel('Сообщение', { exact: true });
  assert(await msg.inputValue());
  await msg.fill('Заявка на счёт. Проверяем реквизиты.');
  await click('Отправить');
  if (mobile) await click('Посмотреть схему');
  await see('Подтвердить схему');
  await fit();
  await p.locator('[data-node="Check"]').click();
  await see('Стоимость одной проверки');
  await click('Подтвердить схему');
  await see('Начать диагностику');
  console.log('BPMN OK');
  await click('Начать диагностику');
  await see('Ответить');
  await p.reload();
  await input('Ответ', '5 рублей');
  const ring = await p.getByLabel('Ответ', { exact: true }).evaluate((field) => {
    const thread = field.closest('.thread');
    const box = field.getBoundingClientRect();
    const left = thread.getBoundingClientRect().left + thread.clientLeft;
    const style = getComputedStyle(field);
    return {
      space: Math.min(box.left - left, left + thread.clientWidth - box.right),
      extent: parseFloat(style.outlineOffset) + parseFloat(style.outlineWidth),
      visible: field.matches(':focus-visible') && style.outlineStyle !== 'none',
    };
  });
  assert(ring.visible && ring.space >= ring.extent, JSON.stringify(ring));
  await click('Ответить');
  await click('Без дополнительного минимума');
  await click('Ответить');
  await see('Отчёт');
  await click('Принять ориентир');
  await click('Подтвердить цель и подготовить PRD');
  await click('Открыть PRD');
  await see('Публичная часть');
  await fit();
  await click('Опубликовать задачу');
  await see('Задача опубликована');
  await see('t1');
  await click('Открыть задачу');
  await see('Номер задачи');
  console.log('publish OK');
  await click('Скопировать номер');
  await see('Выделите и скопируйте вручную.');
  await click('Как использовать номер');
  await fit();
  await click('Выйти');
  const maker = await register('Я исполнитель');
  await p.locator('.list a').first().waitFor();
  assert.equal(await p.locator('.list a').count(), 13);
  assert.equal(await p.locator('.list a').first().getAttribute('href'), '#task/t1');
  const open = async () => {
    await p.locator('.list a').first().click();
    await see('Номер задачи');
  };
  await open();
  assert.equal(await text('Мои чаты').count(), 0);
  assert.equal(await text('Запустить оценку').count(), 0);
  await see('t1');
  await click('Требования и схема');
  await see('Публичный фрагмент');
  await fit();
  assert.equal(await text('Образцы').count(), 0);
  assert.equal(await text('Заявка на счёт. Проверяем реквизиты.').count(), 0);
  await click('Участвовать');
  await see('Отказаться от участия');
  await click('Выйти');
  await login(owner);
  await click('Задачи');
  await open();
  await click('Образцы');
  await see('Заполнить пример');
  assert.equal(await text('Подтвердить комплект').count(), 0);
  for (let i = 0; i < 4; i++) {
    await click('Заполнить пример');
    await click('Добавить пару');
    await p.locator('.pair').nth(i).waitFor();
  }
  await p.locator('.pair').first().click();
  await click('Заменить пару');
  await see('Заполнить пример');
  await click('Подтвердить комплект');
  await see('Тесты готовы');
  await fit();
  console.log('samples OK');
  const switchTo = async (code, customer = false) => {
    await click('Выйти');
    await login(code);
    if (customer) {
      await see('Новый чат');
      await click('Задачи');
    }
    await open();
  };
  await switchTo(maker);
  await click('Инструкция подключения');
  await click('Новая версия');
  await click('Пример расходов');
  await click('Сохранить расчёт');
  await input('Название попытки', 'Моя проверка');
  await click('Запустить оценку');
  await see('Временный ключ');
  await fit();
  assert(
    await p.evaluate(() => {
      const t = document.querySelector('.secret strong')?.textContent;
      return (
        !!t &&
        ![JSON.stringify(localStorage), JSON.stringify(sessionStorage), location.href].some((s) =>
          s.includes(t),
        )
      );
    }),
  );
  await see('Ожидаем согласования расходов');
  console.log('attempt OK');
  await switchTo(owner, true);
  await click('Б-1 · на проверке');
  await input('Причина отклонения', 'Уточните тариф');
  await click('Отклонить расходы');
  await see('Б-1 · отклонено');
  await switchTo(maker);
  await click('Б-1 · отклонено');
  await click('Исправить расходы');
  await p.getByLabel('Обоснование').first().fill('Уточнённый тариф');
  await click('Сохранить расчёт');
  await see('Б-1 · на проверке');
  await switchTo(owner, true);
  await click('Б-1 · на проверке');
  await click('Подтвердить расходы');
  await see('Место 2');
  const order = () =>
    p.locator('.rank .row b').evaluateAll((nodes) => nodes.map((n) => n.innerText.slice(-1)));
  assert.deepEqual(await order(), ['1', '2']);
  await click('Условия · место 2');
  await see('Цена внедрения: 100000 RUB');
  await fit();
  await click('Подтвердить выбор');
  await see('Выбрано · место 2');
  await click('Условия · место 1');
  await click('Подтвердить выбор');
  await see('Выбрано · место 1');
  await click('Условия · место 2');
  await click('Подтвердить выбор');
  await see('Выбрано · место 2');
  await switchTo(maker);
  assert.equal(await text('Новая версия').count(), 0);
  await click('Подтвердить готовность');
  await see('Готовность подтверждена');
  assert.deepEqual(await order(), ['1', '2']);
  await see('Выбрано · место 2');
  console.log('selection OK');
  p.once('dialog', (d) => d.accept());
  await click('Отказаться от участия');
  await see('Участие завершено');
  await switchTo(owner, true);
  assert.equal(await text('Выбрано · место 2').count(), 0);
  await see('Место 1');
  console.log('withdraw OK');
  assert.deepEqual(errors, []);
  console.log('OK');
} finally {
  await browser.close();
}
