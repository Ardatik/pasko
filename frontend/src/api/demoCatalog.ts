import { market } from './demoMarket'
import { create, type Story } from './demoProcess'
import { scenarios } from './demoScenarios'

export function demoCatalog(previous: Story[] = []): Story[] {
  return scenarios.map(
    ({ id, title, context, goal, limit, rule, steps, input, example, exception, solutions }) => {
      const task_id = 'demo-' + id
      const existing = previous.find((s) => s.p.task_id === task_id)
      const story = existing ?? create('demo-owner-' + id, 'demo-process-' + id)
      Object.assign(story.p, { title, task_id, stage: 'published', actions: [] })
      const m = market(story)
      const { task, samples } = m
      // Keep membership, estimates and the original examples behind previous attempts.
      if (existing) {
        task.task_revision++
        for (const a of m.attempts) {
          if (a.sub.mode === 'examples') a.examples ??= m.pairs
        }
      }
      m.pairs = []
      const [at, condition, alternateInput, alternateOutput, mismatch] = exception
      task.title = title
      const status = solutions ? 'Есть рейтинг' : example ? 'Тесты готовы' : 'Ждём образцы'
      task.summary = `${context}. ${goal} До ${limit} мин в среднем. ${status}.`
      task.notice = 'Учебная задача. Заказчик не согласует расходы.'
      task.brief = {
        title,
        goal,
        constraints: [`Среднее время обработки — не более ${limit} мин.`, rule],
        steps: steps.map(([name, description, output], i) => ({
          step_id: `s${i + 1}`,
          title: name,
          description,
          input_description: i === 0 ? input : steps[i - 1][2],
          output_description: output,
          scenarios: [
            { scenario_id: `sc${i + 1}`, label: 'Основной сценарий', required: true },
            ...(i + 1 === at
              ? [{ scenario_id: `sc${at}-review`, label: condition, required: true }]
              : []),
          ],
        })),
      }
      samples.requirements = task.brief.steps.flatMap(({ step_id, description, scenarios }, i) =>
        scenarios.map(({ scenario_id, label, required }, alternate) => {
          const sample_id = `${task_id}-${scenario_id}`
          if (example) {
            const before = alternate ? alternateInput : i === 0 ? example : steps[i - 1][3]
            const after = alternate ? alternateOutput : steps[i][3]
            if (!before || !after) throw new Error(`Неполный пример: ${sample_id}`)
            m.pairs.push({
              sample_id,
              step_id,
              scenario_id,
              warnings: [],
              input: { format: 'json', value: before },
              output: { format: 'json', value: after },
              ...(alternate && mismatch ? { mismatch } : {}),
            })
          }
          return {
            step_id,
            node_id: step_id,
            scenario_id,
            required,
            instructions: alternate ? label : description,
            input_formats: ['json'],
            output_formats: ['json'],
            warnings: [],
            accepted_ids: example ? [sample_id] : [],
          }
        }),
      )
      if (example) {
        task.sandbox_status = samples.sandbox_status = 'ready'
        samples.samples_status = 'completed'
        samples.actions = []
      }
      // The catalog has no signed-in buyer. Its public rankings are demonstration data.
      m.catalogRating = {
        target: { metric: 'mean_minutes', op: '<=', value: String(limit) },
        items: (solutions ?? []).map(([title, minutes, explanation], i) => ({
          solution_id: `${task_id}-${i + 1}`,
          rank: i + 1,
          title,
          explanation,
          executor_label: `Участник ${'АБВ'[i]}`,
          value: String(minutes),
          score_label: `${minutes.toLocaleString('ru-RU')} мин`,
        })),
      }
      return story
    },
  )
}
