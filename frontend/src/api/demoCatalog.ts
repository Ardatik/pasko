import { market, type Market } from './demoMarket'
import { create, uuid, type Story } from './demoProcess'
import { estimate } from './examples'

type Listing = {
  id: string
  title: string
  goal: string
  steps: [string, string]
  input: string
  intermediate: string
  output: string
  examples?: [object, object, object]
  solutions?: string[]
}

const listings: Listing[] = [
  {
    id: 'invoice',
    title: 'Автоматизация выставления счетов',
    goal: 'Подготовить счёт по заказу и передать его на отправку.',
    steps: ['Проверить реквизиты', 'Сформировать счёт'],
    input: 'Заказ и реквизиты покупателя',
    intermediate: 'Проверенный заказ с суммой',
    output: 'Счёт в очереди на отправку',
  },
  {
    id: 'requests',
    title: 'Обработка входящих заявок',
    goal: 'Отделить повторные заявки и назначить ответственный отдел.',
    steps: ['Найти дубликаты', 'Назначить отдел'],
    input: 'Номер и текст заявки',
    intermediate: 'Заявка без повторов',
    output: 'Заявка с назначенным отделом',
  },
  {
    id: 'documents',
    title: 'Проверка документов контрагентов',
    goal: 'Сверить комплект документов и перечислить недостающие позиции.',
    steps: ['Разобрать комплект', 'Сверить со списком'],
    input: 'Перечень файлов контрагента',
    intermediate: 'Распознанные типы документов',
    output: 'Список недостающих документов',
  },
  {
    id: 'returns',
    title: 'Автоматизация возвратов товаров',
    goal: 'Проверить срок возврата и оформить заявку на приём товара.',
    steps: ['Проверить срок', 'Оформить возврат'],
    input: 'Номер возврата и число дней после покупки',
    intermediate: 'Решение о приёме в пределах 14 дней',
    output: 'Возврат с назначенным пунктом приёма',
    examples: [
      { return_id: 'R-12', days: 7 },
      { return_id: 'R-12', eligible: true },
      { return_id: 'R-12', pickup_point: 'Пункт 3' },
    ],
  },
  {
    id: 'support',
    title: 'Классификация обращений клиентов',
    goal: 'Определить тему обращения и направить его в нужную очередь.',
    steps: ['Определить тему', 'Выбрать очередь'],
    input: 'Текст обращения',
    intermediate: 'Тема обращения',
    output: 'Очередь службы поддержки',
    examples: [{ text: 'Где посылка?' }, { topic: 'Доставка' }, { queue: 'Логистика' }],
    solutions: ['Маршрутизация по теме', 'Поиск по ключевым словам'],
  },
]

function addSolution(m: Market, title: string) {
  const owner = uuid()
  const current = {
    ...estimate,
    task_id: m.task.task_id,
    version_label: title,
    implementation_id: uuid(),
    estimate_id: uuid(),
    status: 'approved',
    actions: [],
  }
  m.members[owner] = { id: uuid(), active: true }
  m.costs.push({ owner, current, history: [], events: [] })
  m.attempts.unshift({
    owner,
    due: 0,
    sub: {
      task_id: current.task_id,
      submission_id: uuid(),
      implementation_id: current.implementation_id,
      estimate_id: current.estimate_id,
      estimate_revision: current.estimate_revision,
      solution_id: uuid(),
      title,
      mode: 'evaluation',
      schema_version: 'sch1',
      status: 'evaluated',
      stage: null,
      eligibility: 'eligible',
      notice: null,
    },
  })
}

export function demoCatalog(): Story[] {
  return listings.map(({ id, title, goal, steps, input, intermediate, output, examples, solutions }) => {
    const story = create('demo-owner-' + id, 'demo-process-' + id)
    Object.assign(story.p, { title, task_id: 'demo-' + id, stage: 'published', actions: [] })
    const m = market(story)
    const { task, samples } = m
    task.title = title
    task.summary = goal + (solutions ? ' Есть рейтинг.' : examples ? ' Тесты готовы.' : '')
    task.brief = {
      title,
      goal,
      constraints: ['Среднее время обработки — не более 9 минут.'],
      steps: steps.map((name, i) => ({
        step_id: `s${i + 1}`,
        title: name,
        description: `${name} по входным данным.`,
        input_description: i === 0 ? input : intermediate,
        output_description: i === 0 ? intermediate : output,
        scenarios: [{ scenario_id: `sc${i + 1}`, label: 'Основной сценарий', required: true }],
      })),
    }
    samples.requirements = task.brief.steps.map(({ step_id, title, scenarios }, i) => {
      const scenario_id = scenarios[0].scenario_id
      const sample_id = `${task.task_id}-${step_id}`
      if (examples) {
        m.pairs.push({
          sample_id,
          step_id,
          scenario_id,
          warnings: [],
          input: { format: 'json', value: examples[i] },
          output: { format: 'json', value: examples[i + 1] },
        })
      }
      return {
        step_id,
        node_id: step_id,
        scenario_id,
        instructions: title,
        required: true,
        input_formats: ['json'],
        output_formats: ['json'],
        warnings: [],
        accepted_ids: examples ? [sample_id] : [],
      }
    })
    if (examples) {
      task.sandbox_status = samples.sandbox_status = 'ready'
      samples.samples_status = 'completed'
      samples.actions = []
    }
    for (const solution of solutions ?? []) addSolution(m, solution)
    return story
  })
}
