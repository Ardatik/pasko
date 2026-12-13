# 04 · Заказчик: согласование, выбор PRD и передача образцов

[Все экраны](00_FRONTEND_API.md) · [Общие правила](01_COMMON.md) · [Отчёт D5](03_DIAGNOSTICS.md#d5) · [Задача, рейтинг и выбор решения](05_TASKS_RATING.md) · **Черновик 0.2**

Пути после `/api/ui/v1`. Только Заказчик с доступом к процессу. Обязательные заголовки и проверка повтора — [раздел 01](01_COMMON.md#c2). Заказчик **согласует уровень улучшения**, затем **выбирает PRD**, а после испытаний отдельно **выбирает решение Исполнителя**. Ни одно действие не подразумевает следующее автоматически, кроме прямо указанной публикации при выборе PRD.

## Согласование на языке Заказчика

**Пример из D5:** сейчас 12 минут, найденные варианты — 10 и 8 минут. Предложение — 9 минут. «Согласен на 9» означает «в среднем не дольше 9 минут», а не «найти вариант ровно на 9». Согласованный уровень — обязательный порог. Сводка и уточнение появляются в том же диалоге, подтверждение — отдельное действие A3. Остальные обязательные ограничения не ослабляются.

<a id="a1"></a>
## A1 · POST /diagnoses/{diagnosis_id}/targets

**«Принять ориентир» или «Предложить свой вариант».** Только при действии `propose_target` и актуальном полном отчёте. Вход: `base_revision:Rev` процесса, `report_id:ID`, `source:suggestion / custom`. Для `custom` обязательно `text:Text`, для `suggestion` текст запрещён: сервер берёт собственное предложение из отчёта. Команда создаёт **предпросмотр**, ещё не PRD. Новая осознанная формулировка — новый ключ, предыдущий неподтверждённый предпросмотр теряет актуальность.

```json
{"base_revision":11,"report_id":"r1","source":"custom","text":"Пусть от заявки до отправки счёта проходит в среднем не больше девяти минут."}
```

`202` → `{process_id:ID, revision:Rev, proposal_id:ID, status:"interpreting"}`. Затем читать A2.

```json
{"process_id":"p1","revision":12,"proposal_id":"a1","status":"interpreting"}
```

`409 REPORT_STALE` — перечитать D2/D5. `422 NO_SUGGESTION` — нет вычисленного ориентира, не заменять нулём. Порог не задаёт новую главную метрику. Изменение главной цели или ограничений требует возврата к модели и нового расчёта, а не переименования готового отчёта.

<a id="a2"></a>
## A2 · GET /diagnoses/{diagnosis_id}/agreement

`200 Agreement` → текущее состояние, в том числе после перезагрузки. Для отчёта, пригодного для согласования, если предложение ещё не существует — `status=empty`, `proposal_id`, `target`, `text`, `prompt` равны `null`, массивы пустые.

| Поле | Тип и назначение |
|---|---|
| `diagnosis_id`, `report_id`, `revision`, `proposal_id` | `ID`, `ID`, `Rev` процесса, `ID?` текущего предложения |
| `status` | `empty / interpreting / clarify / preview / unattainable / confirmed / failed` |
| `text`, `prompt` | `Text?`, `Text?` — понятное толкование и, при необходимости, следующий вопрос |
| `target` | `Limit?` из 01. Для `min` — `<=`, для `max` — `>=`. Значение — целевой уровень, не величина дельты. Метрика совпадает с главной в отчёте. |
| `eligible_variant_ids` | `ID[]` — варианты из D5, удовлетворяющие порогу по правилам Backend. Интерфейс не отбирает их по округлённым значениям. |
| `issues` | `Issue[]` — причины отказа или уточнения |

```json
{"diagnosis_id":"d1","report_id":"r1","revision":13,"proposal_id":"a1","status":"preview","text":"Среднее время до отправки — не более 9 минут. Лимит 12 ₽ за счёт сохраняется.","prompt":null,"target":{"metric":"mean_minutes","op":"<=","value":"9"},"eligible_variant_ids":["b2"],"issues":[]}
```

Ветка отказа, если Заказчик вместо 9 минут попросил 6. Это `200` с предметным состоянием, а не техническая ошибка:

```json
{"diagnosis_id":"d1","report_id":"r1","revision":13,"proposal_id":"a_alt","status":"unattainable","text":"Среди проверенных вариантов минимальное среднее время — 8 минут.","prompt":"Какой порог вы готовы рассмотреть?","target":{"metric":"mean_minutes","op":"<=","value":"6"},"eligible_variant_ids":[],"issues":[]}
```

`interpreting` → опрашивать A2. `clarify` → показать `prompt` и отправить уточнённую формулировку через A1. `unattainable` → ни один из проверенных вариантов не достигает порога; показать диапазон из отчёта, дать пересмотреть цель, **не снижать её автоматически**. `preview` → показать цель и ограничения, запросить подтверждение только с `confirm_target`. `confirmed` → A4. `failed` → показать контекст ошибки, новую попытку давать по P3. Неполный поиск не даёт `unattainable`.

<a id="a3"></a>
## A3 · POST /diagnoses/{diagnosis_id}/agreement/confirm

**«Подтвердить цель и подготовить PRD».** Тело: `base_revision:Rev`, `report_id:ID`, `proposal_id:ID`. Перед подтверждением показать именно текст A2 и сохраняемые ограничения. Формулы, произвольные ID вариантов и новые пороги с фронтенда не принимать. `202` → `{process_id:ID, revision:Rev, proposal_id:ID, status:"generating"}`. Согласованный порог сохраняется; генерация продолжается без открытого браузера. Читать A4.

```json
{"base_revision":13,"report_id":"r1","proposal_id":"a1"}
```

```json
{"process_id":"p1","revision":14,"proposal_id":"a1","status":"generating"}
```

`409 PROPOSAL_STALE` — предложение или отчёт заменены, показать свежий A2. `422 TARGET_NOT_FEASIBLE` — вернуться к A1 без создания документов. Если операция уже принята, но сама генерация **затем** завершилась ошибкой, при `retry_prds` допускается новый ключ с актуальной ревизией и тем же подтверждённым `proposal_id`: повторить только генерацию, не добавлять второе согласование. Потеря ответа — C2, не новая генерация.

## Выбор PRD

<a id="a4"></a>
## A4 · GET /diagnoses/{diagnosis_id}/prds

`200` → `{diagnosis_id:ID, revision:Rev, proposal_id:ID, status:generating / ready / failed / published, items:PrdRef[], selected_prd_id:ID?, task_id:ID?, issues:Issue[]}`. `PrdRef` = `{prd_id:ID, variant_id:ID, title:Text, changed_node_ids:BpmnId[]}`. До подтверждения — `409 TARGET_NOT_CONFIRMED` → A2. `generating` — опрашивать A4, пустой массив не означает отказа. `failed` — показать причину, сверить P3. `ready` — непустой список, можно открыть A5. `published` — восстановить выбранный документ и задачу по двум последним ID. Готовить один документ на каждый прошедший согласованный порог вариант; это не выбор только первого варианта сервером.

```json
{"diagnosis_id":"d1","revision":15,"proposal_id":"a1","status":"ready","items":[{"prd_id":"prd2","variant_id":"b2","title":"Проверка реквизитов и отправка счёта","changed_node_ids":["Check","Send"]}],"selected_prd_id":null,"task_id":null,"issues":[]}
```

<a id="a5"></a>
## A5 · GET /prds/{prd_id}

`200` → `PrdRef` плюс `diagnosis_id:ID`, `proposal_id:ID`, `target:Limit`, `limits:Limit[]`, `publication:PublicBrief`, `fragment_xml:string` (обезличенный XML с разметкой фрагмента, для краткости в примере A5 это поле опущено). `prd_id` адресует неизменяемую редакцию; пересозданная редакция имеет другой ID. Клиент показывает сравнение по `variant_id` из D5 и **ровно те данные**, которые увидит Исполнитель, из `publication`. Если увидел ошибку, не публикует. Заказчик выбирает один PRD без редактирования. В предпросмотре показать и соответствующий безопасный фрагмент BPMN, не выдавать его за весь процесс.

`PublicBrief` = `{title:Text, goal:Text, constraints:Text[], steps:PublicStep[]}`. `PublicStep` = `{step_id:ID, title:Text, description:Text, input_description:Text, output_description:Text, scenarios:Scenario[]}`. `Scenario` = `{scenario_id:ID,label:Text,required:boolean}`; `step_id` и `scenario_id` — стабильные публичные ID внутри задачи, проходят в A7 без переименования. Описание цели, ограничений, входа, результата и сценариев **без предписанного способа реализации**. Никаких реплик, источников, реальных образцов, внутренних BPMN ID или секретов. Публичный текст должен быть проверен на отсутствие приватных сведений; скрытия полей самим браузером недостаточно.

Пример A5 без поля `fragment_xml`:

```json
{
  "prd_id": "prd2",
  "variant_id": "b2",
  "title": "Проверка реквизитов и отправка счёта",
  "changed_node_ids": [
    "Check",
    "Send"
  ],
  "diagnosis_id": "d1",
  "proposal_id": "a1",
  "target": {
    "metric": "mean_minutes",
    "op": "<=",
    "value": "9"
  },
  "limits": [
    {
      "metric": "cost",
      "op": "<=",
      "value": "12"
    }
  ],
  "publication": {
    "title": "Проверка реквизитов и отправка счёта",
    "goal": "От заявки до отправки счёта в среднем не более 9 минут.",
    "constraints": [
      "Затраты не выше 12 ₽ на выданный счёт."
    ],
    "steps": [
      {
        "step_id": "s1",
        "title": "Проверка",
        "description": "Определить полноту реквизитов заказа.",
        "input_description": "Карточка заказа с номером или явным пропуском.",
        "output_description": "Номер, признак полноты, список пропусков.",
        "scenarios": [
          {
            "scenario_id": "sc1",
            "label": "Номер заказа есть",
            "required": true
          },
          {
            "scenario_id": "sc2",
            "label": "Нет номера заказа",
            "required": true
          }
        ]
      },
      {
        "step_id": "s2",
        "title": "Отправка",
        "description": "Имитировать отправку счёта только при полных реквизитах. Реальная отправка запрещена.",
        "input_description": "Номер, признак полноты, список пропусков.",
        "output_description": "Признак отправки и причина отказа при наличии.",
        "scenarios": [
          {
            "scenario_id": "sc3",
            "label": "Допустить отправку",
            "required": true
          },
          {
            "scenario_id": "sc4",
            "label": "Остановить отправку при пропуске",
            "required": true
          }
        ]
      }
    ]
  }
}
```

<a id="a6"></a>
## A6 · POST /diagnoses/{diagnosis_id}/publication

**«Выбрать PRD и опубликовать задачу».** До нажатия показать предупреждение о публикации, а не кнопку «Далее». Тело: `base_revision:Rev`, `proposal_id:ID`, `prd_id:ID` из текущего A4. Не принимать новый текст задачи от браузера. Только при `publish_prd`.

```json
{"base_revision":15,"proposal_id":"a1","prd_id":"prd2"}
```

`201` → `{process_id:ID, revision:Rev, selected_prd_id:ID, task_id:ID, publication_status:"published", samples_status:"requested", sandbox_status:"waiting_samples"}`.

```json
{"process_id":"p1","revision":16,"selected_prd_id":"prd2","task_id":"t1","publication_status":"published","samples_status":"requested","sandbox_status":"waiting_samples"}
```

Одна команда фиксирует выбор, создаёт **одну видимую задачу** и запрос образцов для Заказчика. С этого момента карточка видна Исполнителю в T1, даже когда образцов нет. Клиент не выполняет вторую команду «опубликовать». Подготовка тестов не входит в условие успешной публикации. При недоступности подсистемы образцов не показывать противоречивую пару «задача есть, запрос не создан»: сохранять обе обязанности вместе.

`409 PRD_STALE` → обновить A4/A5. `409 ALREADY_PUBLISHED` → восстановить существующую задачу по A4, не подменять выбранный PRD другой вкладкой. При обрыве → C2, P3 и A4; если `selected_prd_id` другой, показать конфликт. `422 PUBLICATION_NOT_SAFE` → не публиковать, показать замечания без приватного содержимого. После публикации не менять PRD, фрагмент и условия испытаний. Редактирование заголовка и описания каталога — [T10](05_TASKS_RATING.md#t10).

## Примеры входов и выходов — только приватная сторона

**Согласовано.** Специализированный агент определяет требования по узлам из выбранного PRD. Backend проверяет их и даёт описание полей, а не произвольный HTML. Для каждого обязательного сценария каждого изменяемого узла нужна хотя бы одна принятая связанная пара. При загрузке Backend проверяет формат и соответствие шагу. Агент предупреждает о сомнительной паре, но не заменяет эталон. Содержание всех пар подтверждает Заказчик отдельным действием. Запускать генерацию синтетических тестов только после этого. Разработку Исполнителя не блокировать до готовности тестов.

**Предложение формата.** A7–A12 только владельцу процесса, даже участнику-Исполнителю → `403 FORBIDDEN`. Хранить приватно. Не включать реальные данные в тестовые задания, публичные схемы и фрагмент. До решения об обработке данных демонстрировать на синтетике. `base_revision` берётся из A7; изменение набора, замечаний или статуса увеличивает ревизию. При конфликте перечитать A7, сверить пары, сохранить несданный ввод. Использовать [C2](01_COMMON.md#c2) для неясного исхода записи. Список `actions` относится к комплекту: `add_sample`, `replace_sample`, `delete_sample`, `confirm_samples`.

<a id="a7"></a>
## A7 · GET /tasks/{task_id}/samples

`200 SampleSet` = `{task_id:ID,process_id:ID,revision:Rev,samples_status:SampleState,sandbox_status:SandboxStatus,requirements:Requirement[],actions:string[],issues:Issue[]}`. `SandboxStatus` — [T2](05_TASKS_RATING.md#t2). `Requirement` = `{step_id:ID,node_id:BpmnId,scenario_id:ID,required:boolean,instructions:Text,input_formats:Format[],output_formats:Format[],accepted_ids:ID[],warnings:Text[]}`. Одна строка на сочетание шага и сценария. Внутренний `node_id` виден здесь только Заказчику. Требования ещё формируются → `requested`, список пуст, действий нет; не считать пустой список достаточным. Ошибку формирования показывать с `issues`.

| SampleState | Что делать |
|---|---|
| `requested`, `partial` | Показать форму, отсутствующие пары, замечания и сохранённые данные. Не активировать подтверждение. |
| `ready_for_confirmation` | Обязательные сценарии покрыты. Можно заменить пару, удалить или проверить сводку и подтвердить. |
| `confirmed`, `processing` | Набор зафиксирован; показывать прогресс по A7/T2, повторно не отправлять. |
| `completed`, `failed` | Остановить опрос; показать готовность либо причину сбоя. Не снимать публикацию. |

Пример A7 после получения требований:

```json
{"task_id":"t1","process_id":"p1","revision":16,"samples_status":"requested","sandbox_status":"waiting_samples","requirements":[{"step_id":"s1","node_id":"Check","scenario_id":"sc1","required":true,"instructions":"Номер заказа есть","input_formats":["json"],"output_formats":["json"],"accepted_ids":[],"warnings":[]},{"step_id":"s1","node_id":"Check","scenario_id":"sc2","required":true,"instructions":"Нет номера заказа","input_formats":["json"],"output_formats":["json"],"accepted_ids":[],"warnings":[]},{"step_id":"s2","node_id":"Send","scenario_id":"sc3","required":true,"instructions":"Допустить отправку","input_formats":["json"],"output_formats":["json"],"accepted_ids":[],"warnings":[]},{"step_id":"s2","node_id":"Send","scenario_id":"sc4","required":true,"instructions":"Остановить отправку при пропуске","input_formats":["json"],"output_formats":["json"],"accepted_ids":[],"warnings":[]}],"actions":["add_sample"],"issues":[]}
```

<a id="a8"></a>
## A8 · POST /tasks/{task_id}/samples

`PairInput` = `{base_revision:Rev,step_id:ID,scenario_id:ID,input:Part,output:Part}`. Одна неделимая пара. `Format` — `text / json / csv / xlsx / pdf / png / jpeg`. Для JSON или текста `Part={format:Format,value:JSON}` (для текста непустая строка, для JSON значение по требованию). Для файла `Part={format:Format,part:input_file / output_file}`. Если есть хотя бы один файл, отправить `multipart/form-data`: `metadata` с JSON объекта PairInput, затем по одному бинарному полю с точно указанным именем на каждую файловую сторону; иначе обычный JSON. Типы и фактическое содержимое проверяет Backend. Файлы Excel, CSV, PDF и изображения не исполнять; лимиты согласовать до интеграции. Не разделять вход и выход на независимые загрузки.

`201 SampleSaved` = `{task_id:ID,sample_id:ID,step_id:ID,scenario_id:ID,revision:Rev,samples_status:SampleState,sandbox_status:SandboxStatus}`. `422 SAMPLE_INVALID / SCENARIO_MISMATCH` → сохранить обе части формы, показать поле. `409 SAMPLES_CLOSED` → перечитать комплект. Потеря ответа → C2, A7, не создавать новую пару.

```json
{"base_revision":16,"step_id":"s1","scenario_id":"sc1","input":{"format":"json","value":{"order_ref":"demo-7"}},"output":{"format":"json","value":{"order_ref":"demo-7","valid":true,"missing":[]}}}
```

```json
{"task_id":"t1","sample_id":"sample1","step_id":"s1","scenario_id":"sc1","revision":17,"samples_status":"partial","sandbox_status":"waiting_samples"}
```

<a id="a9"></a>
## A9 · GET /tasks/{task_id}/samples/{sample_id}

Без query вернуть `200` → `SampleSaved` с текущей ревизией и состояниями плюс `input,output,warnings:Text[]` (предупреждения — массив строк; вход и выход — `Part`, вместо `part` для файла — `filename:Text, size_bytes:integer`). Для файла `?side=input` либо `?side=output` → `200` бинарное вложение выбранной стороны с проверкой доступа, без постоянной публичной ссылки. Например, `side=input` при файловом входе возвращает только его, не чужой выход. Пример: `sample1` → `demo-7` и `valid=true`. Чужая пара → `404`; не включать её в ошибку.

<a id="a10"></a>
## A10 · PUT /tasks/{task_id}/samples/{sample_id}

При `replace_sample` полный `PairInput` (A8), тот же шаг и сценарий. Сохранить под прежним `sample_id`, заново проверить обе стороны; `200 SampleSaved` → A7. Пример: заменить номер и ожидаемое значение в `sample1` вместе. `422 SAMPLE_INVALID` → прежняя пара остаётся. `409 SAMPLES_CLOSED` → только просмотр.

<a id="a11"></a>
## A11 · DELETE /tasks/{task_id}/samples/{sample_id}

При `delete_sample` query `base_revision:Rev`. `200 SampleSet` (A7). Если удалить последнюю пару `sc1` при заполненных остальных, статус снова `partial`, подтверждение недоступно. `409 SAMPLES_CLOSED` → A7. То же намерение с тем же ключом не удаляет другую пару.

<a id="a12"></a>
## A12 · POST /tasks/{task_id}/samples/confirm

При `confirm_samples` после сверки всех пар и предупреждений передать `{base_revision:Rev}`. Backend неделимо проверяет точный набор и покрытие, фиксирует его и одно задание на подготовку. `202` → `{task_id:ID,revision:Rev,samples_status:confirmed,sandbox_status:preparing}`. `422 MISSING_SCENARIO` → подсветить пропуск по `issues[].field`, `409 REVISION_CONFLICT` → не подтверждать автоматически изменившийся комплект. Если генерация завершилась ошибкой, A7/T2 покажут `failed`; это не отказ A12. Повторную подготовку после технического сбоя отделить от пользовательского подтверждения.

Пример: после `sample1` добавлены ещё три пары для `sc2`, `sc3`, `sc4`. Ревизия 20, `ready_for_confirmation`.

```json
{"base_revision":20}
```

```json
{"task_id":"t1","revision":21,"samples_status":"confirmed","sandbox_status":"preparing"}
```
