import { chromium } from 'playwright';
import assert from 'node:assert/strict';

const browser = await chromium.launch();
try {
  const p = await browser.newPage({ viewport: { width: 390, height: 844 } });
  p.setDefaultTimeout(5000);
  const errors = [];
  p.on('pageerror', (e) => errors.push(e.name));
  const click = (name) => p.getByText(name, { exact: true }).first().click();
  const list = p.locator('.list a');
  const titles = [
    'Автоматизация выставления счетов',
    'Обработка входящих заявок',
    'Проверка документов контрагентов',
    'Автоматизация возвратов товаров',
    'Классификация обращений клиентов',
    'Сверка поставки с заказом',
    'Перенос окна доставки',
    'Согласование командировки',
    'Проверка авансового отчёта',
    'Бронирование товара в магазине',
    'Планирование обслуживания оборудования',
    'Запись на пробное занятие',
  ];
  const minutes = [9, 5, 25, 12, 3, 18, 7, 30, 20, 4, 45, 6];
  const ratings = [0, 0, 0, 0, 2, 3, 2, 0, 2, 3, 0, 0];
  const register = async (role) => {
    await click(role);
    await click('Нет кода');
    await click('Продолжить');
  };
  await p.goto(process.env.URL);
  await register('Я исполнитель');
  await p.locator('.list').waitFor();
  assert.deepEqual(await list.locator('h2').allTextContents(), titles);
  await click('Мои задачи');
  await p.getByText('Задач пока нет.').waitFor();
  await click('Все задачи');
  for (const [i, title] of titles.entries()) {
    await click(title);
    await p.getByRole('button', { name: 'Участвовать', exact: true }).waitFor();
    await click('Требования и схема');
    await p.getByText('Публичный фрагмент').waitFor();
    assert.equal(await p.locator('.docblock article h2').innerText(), title);
    const ready = ![1, 2, 10].includes(i);
    assert.equal(await p.getByText('Тесты готовы', { exact: true }).count(), ready ? 1 : 0);
    const steps = await p.locator('.fragment [data-node] text').allTextContents();
    assert(steps.length >= 4);
    const height = await p
      .locator('.fragment text')
      .first()
      .evaluate((el) => el.getBoundingClientRect().height);
    assert(height >= 15, `${title}: подпись схемы ${height}px`);
    assert.equal(
      await p.locator('.fragment svg polyline, .fragment svg path[marker-end]').count(),
      steps.length - 1,
    );
    assert((await p.locator('article > div > small').count()) > steps.length);
    assert.deepEqual(
      await p.locator('article > div > h3').allTextContents(),
      steps.map((step, index) => `s${index + 1} · ${step}`),
    );
    await p.getByText('Рейтинг', { exact: true }).waitFor();
    await p.getByText(`Среднее время, мин <= ${minutes[i]}`, { exact: true }).waitFor();
    assert.equal(await p.locator('.rank').count(), ratings[i]);
    const scores = await p.locator('.rank strong').allTextContents();
    assert.equal(scores.length, ratings[i]);
    const values = scores.map((s) => parseFloat(s.replace(',', '.')));
    assert(values.every((n, k) => n <= minutes[i] && (k === 0 || n > values[k - 1])));
    assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await click('К задачам');
  }
  await click(titles[3]);
  await click('Участвовать');
  await p.getByText('Отказаться от участия').waitFor();
  await click('Инструкция подключения');
  await p.getByText(/шаги s1, s2, s3, s4\./).waitFor();
  await p.getByLabel('Название попытки').fill('Возврат');
  await click('Проверить на примерах');
  await click('Подробности примеров');
  await p.getByText(/pickup_point/).waitFor();
  assert.equal(await p.getByText(/return_id/).count(), 2);
  const details = async () =>
    (
      await p
        .locator('details[open] > summary')
        .filter({ hasText: 'Подробности примеров' })
        .locator('..')
        .locator('p')
        .allTextContents()
    ).map((line) => JSON.parse(line));
  const returns = await details();
  assert.equal(returns.length, 5);
  assert.equal(returns.find((d) => d.input.days === 14).expected.eligible, true);
  assert.equal(returns.find((d) => d.input.days === 15).expected.action, 'Ручная проверка');
  await p.getByText('шаги: 5 из 5, таймаутов 0').waitFor();
  await click('К задачам');
  await click('Мои задачи');
  await p.waitForURL('**/#mine');
  await p.reload();
  await list.first().waitFor();
  assert.deepEqual(await list.locator('h2').allTextContents(), [titles[3]]);
  await click('Все задачи');
  await p.getByText(titles[0], { exact: true }).waitFor();
  assert.equal(await list.count(), titles.length);
  await click(titles[5]);
  await click('Участвовать');
  await p.getByLabel('Название попытки').fill('Приёмка');
  await click('Проверить на примерах');
  await click('Подробности примеров');
  const receipt = await details();
  assert.equal(receipt.length, 6);
  const failed = receipt.filter((d) => !d.passed);
  assert.equal(failed.length, 1);
  assert.equal(failed[0].input.scanned, 98);
  assert.equal(failed[0].expected.posted, false);
  assert.equal(failed[0].actual.posted, true);
  await p.getByText('шаги: 5 из 6, таймаутов 0').waitFor();
  await click('К задачам');
  await click(titles[1]);
  await click('Участвовать');
  await p.getByText('Отказаться от участия').waitFor();
  assert.equal(await p.getByText('Проверить на примерах').count(), 0);
  await click('К задачам');
  await list.first().waitFor();
  // Simulate the five-task storage format with an existing two-step example run.
  await p.evaluate(() => {
    const db = JSON.parse(localStorage.getItem('pasko-demo-02'));
    db.catalog = db.catalog.slice(0, 5);
    for (const { market } of db.catalog) {
      delete market.catalogRating;
      market.task.brief.steps = market.task.brief.steps.slice(0, 2);
      market.pairs = market.pairs.slice(0, 2);
    }
    localStorage.setItem('pasko-demo-02', JSON.stringify(db));
  });
  await p.reload();
  await p.getByText(titles.at(-1), { exact: true }).waitFor();
  assert.equal(await list.count(), titles.length);
  await click('Мои задачи');
  await p.waitForURL('**/#mine');
  await p.getByText(titles[0], { exact: true }).waitFor({ state: 'detached' });
  await list.first().waitFor();
  assert.deepEqual(await list.locator('h2').allTextContents(), [titles[1], titles[3]]);
  await click(titles[3]);
  await click('Подробности примеров');
  assert.equal((await details()).length, 2);
  await p.getByLabel('Название попытки').fill('После обновления');
  await click('Проверить на примерах');
  await p.getByText('шаги: 5 из 5, таймаутов 0').waitFor();
  await click('Выйти');
  await register('Я заказчик');
  await click('Задачи');
  await p.getByText('Задач пока нет.').waitFor();
  await click('Мои чаты');
  await click('Новый чат');
  await p.waitForURL('**/#chat/p1');
  assert.deepEqual(errors, []);
  console.log('Demo catalog, samples, membership and customer isolation OK');
} finally {
  await browser.close();
}
