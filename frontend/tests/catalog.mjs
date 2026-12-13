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
  ];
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
    assert.equal(await p.getByText('Тесты готовы', { exact: true }).count(), i >= 3 ? 1 : 0);
    const steps = await p.locator('.fragment [data-node] text').allTextContents();
    assert.equal(steps.length, 2);
    assert.deepEqual(
      await p.locator('article > div > h3').allTextContents(),
      steps.map((step, index) => `s${index + 1} · ${step}`),
    );
    await p.getByText('Рейтинг', { exact: true }).waitFor();
    assert.equal(await p.locator('.rank').count(), i === 4 ? 2 : 0);
    assert(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await click('К задачам');
  }
  await click(titles[3]);
  await click('Участвовать');
  await p.getByText('Отказаться от участия').waitFor();
  await p.getByLabel('Название попытки').fill('Возврат');
  await click('Проверить на примерах');
  await click('Подробности примеров');
  await p.getByText(/pickup_point/).waitFor();
  assert.equal(await p.getByText(/return_id/).count(), 2);
  await click('К задачам');
  await click('Мои задачи');
  await p.waitForURL('**/#mine');
  await p.reload();
  await list.first().waitFor();
  assert.deepEqual(await list.locator('h2').allTextContents(), [titles[3]]);
  await click('Все задачи');
  await p.getByText(titles[0], { exact: true }).waitFor();
  assert.equal(await list.count(), 5);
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
