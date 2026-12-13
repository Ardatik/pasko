# 02 · Заказчик: интервью, карточки и схема BPMN

[Все экраны](00_FRONTEND_API.md) · [Общие типы, права, ошибки, повторы](01_COMMON.md) · [Передача в диагностику](03_DIAGNOSTICS.md#d1) · **Черновик 0.2**

Пути после `/api/ui/v1`. Только Заказчик с доступом к процессу. Здесь и далее обязательны общие заголовки всех записей. Backend владеет интервью, историей, версиями модели и привязками к источникам. Клиент хранит только черновой ввод и отображает полученную версию. Основной сценарий: рассказ → черновик → исправление → подтверждение маршрута → подготовка диагностики. Неполные числа не запрещают увидеть и подтвердить маршрут.

<a id="p1"></a>
## P1 · GET /processes

**«Мои процессы»** → `200 Page<ProcessRef>` в порядке последнего изменения, при равенстве — по `process_id`. `ProcessRef` = `{process_id:ID,title:Text,revision:Rev,stage:код P3,version_id:ID?,diagnosis_id:ID?,task_id:ID?}`. Только доступные процессы активного пространства. Фильтры не обязательны: `stage` из P3, `cursor`, `limit`. После перезагрузки не создавать новый процесс, если уже известен ID. Пустая страница без продолжения при первом запросе — предложить начать интервью; ошибка — предложить повторить чтение.

```json
{"items":[{"process_id":"p1","title":"Отправка счёта","revision":6,"stage":"interview","version_id":"v3","diagnosis_id":null,"task_id":null}],"next_cursor":null}
```

<a id="p2"></a>
## P2 · POST /processes

**«Начать интервью»** → при `create_process` создать один процесс и связанный диалог. Тело `{}`. Сразу открыть чат без формы названия. Backend даёт рабочий заголовок и автоматически уточняет его по рассказу, не перезаписывая ручное название P13. `201 Process` по P3. `403 FORBIDDEN` — не открывать кабинет Заказчика другой роли. При обрыве проверить C2; повтор не создаёт второе интервью.

```json
{}
```

```json
{"process_id":"p1","title":"Новый процесс","revision":1,"stage":"interview","version_id":null,"diagnosis_id":null,"task_id":null,"actions":["send_message"],"turn":{"status":"idle","message_id":null,"issue":null}}
```

<a id="p3"></a>
## P3 · GET /processes/{process_id}

**Возврат и обновление экрана.** `200 Process` = все поля `ProcessRef` плюс `actions` и `turn`. Параметры только в пути. Не запускает AI. Чужой процесс — `404`.

| Поле | Тип | Значение |
|---|---|---|
| `process_id`, `title`, `revision` | `ID`, `Text`, `Rev` | Процесс, название, версия состояния, которую передавать в `base_revision` |
| `stage` | `interview / diagnosis / agreement / prds / published` | Куда вернуться: P4/P6, D2, A2, A4 или T2 и A7 соответственно |
| `version_id` | `ID?` | Последний снимок модели, `null` до первого черновика |
| `diagnosis_id`, `task_id` | `ID?`, `ID?` | Активная диагностика и опубликованная задача, пока не появились — `null` |
| `actions` | `string[]` | Разрешённые **сейчас** команды процесса из таблицы ниже. Чтение доступных данных не требует кода действия. |
| `turn` | `{status:idle / processing / failed, message_id:ID?, issue:Issue?}` | Обработка реплики интервью. При `processing` — ID входной реплики, при `failed` — ещё и причина; `idle` — оба значения `null`. |

| Код действия | Операция | Код действия | Операция |
|---|---|---|---|
| `send_message` | P5 | `edit_model` | P8, P11–P12 |
| `confirm_route` | P9 | `revise_model` | P10 |
| `start_diagnosis` | D1 | `answer_question` | D3 |
| `retry_diagnosis` | D4 | `propose_target` | A1 |
| `confirm_target` | A3 | `retry_prds` | A3 с тем же предложением после явного отказа генерации |
| `publish_prd` | A6 | `rename_process` | P13 |
| `accept_change` | P15 | `reject_change` | P16 |

Если Заказчик вернулся к ранее переданному процессу, предложить P17 для истории; `superseded` не позволяет начать согласование по прошлому отчёту. После публикации возможность менять образцы определяет A7, а не P3. Если P3 показывает `accept_change` или `reject_change`, получить P14; пока предложение не разрешено, P9 недоступно.

Пример P3 перед передачей. При возврате после успешной диагностики с `stage=diagnosis` маршрут P3 → D2 → D5 остаётся тем же, даже если опроса уже нет. `stage=agreement` начинается с первого принятого A1, `prds` — с принятого A3, `published` — с A6. При повторном открытии восстанавливать только действия текущей версии.

```json
{"process_id":"p1","title":"Отправка счёта","revision":6,"stage":"interview","version_id":"v3","diagnosis_id":null,"task_id":null,"actions":["revise_model","start_diagnosis"],"turn":{"status":"idle","message_id":null,"issue":null}}
```

Когда после смены этапа меняется набор кнопок, убирать действия предыдущего этапа. При `processing` показать отправленную реплику и индикатор, опрашивать P3. На смене `revision` перечитать нужные разделы. Не показывать модель, отчёт или PRD от другого `version_id` как действующие. Если в двух чтениях ревизии несовместимы — сначала обновить P3. В этой редакции одновременно обрабатывается одна реплика на процесс; `409 TURN_PENDING` — не потерять новый ввод.

<a id="p4"></a>
## P4 · GET /processes/{process_id}/messages

`200 Page<Message>`; первая страница содержит последние сообщения, внутри страницы порядок по возрастанию `position`. `next_cursor` ведёт к более ранним. Склеивать по `message_id`; после смены ревизии заново запросить свежую страницу. История видимого разговора включает вопросы диагностики и ответы человека, но не внутренние рассуждения, промпты и служебные запуски. Ответ на открытый вопрос — **D3**, не повторная отправка через P5.

Показывать один открытый вопрос в этом же диалоге. При готовности к передаче агент сообщает об этом в чате, но кнопку активирует только `start_diagnosis` из P3. Ответы по согласованию идут через A1, остальные реплики интервью — P5.

`Message` = `{message_id:ID, position:integer, role:user / assistant, text:Text, question_id:ID?, created_at:Time}`. `position` — положительный номер в этом диалоге; `question_id` связывает вопрос диагностики с D2, иначе `null`. До первой реплики приглашение может отрисовать сам экран. `409 CURSOR_EXPIRED` → обновить последнюю страницу.

```json
{"items":[{"message_id":"m1","position":1,"role":"user","text":"После заявки проверяем реквизиты и отправляем счёт.","question_id":null,"created_at":"2026-12-13T10:00:00Z"}],"next_cursor":null}
```

<a id="p5"></a>
## P5 · POST /processes/{process_id}/messages

Вход: `base_revision:Rev`, `text:Text`, `node_id?:BpmnId` — если человек исправляет шаг из карточки. `202` → `{process_id:ID, revision:Rev, message_id:ID, status:"processing"}`. Backend сохраняет одну реплику **до** фоновой обработки. P3 → P4 и P6. Текст правки — новая реплика; исходное сообщение не затирается. Каждая успешная обработка даёт не более одного видимого ответа, модель может пока оставаться `null`.

```json
{"base_revision":1,"text":"После заявки проверяем реквизиты и отправляем счёт."}
```

```json
{"process_id":"p1","revision":2,"message_id":"m1","status":"processing"}
```

`422 NODE_NOT_IN_VERSION` — обновить схему и выбрать шаг заново. Если обработка уже принятой реплики не удалась, P3 вернёт `turn.status=failed`, P4 сохранит ввод. Показать причину и доступные действия: новая уточняющая реплика или ручное заполнение P8 при наличии модели. Не дублировать `m1` ради опроса.

<a id="p6"></a>
## P6 · GET /processes/{process_id}/model

**Текущая схема и карточки.** Схема строится по мере разговора. Из P6 открываются динамические карточки с фактами, единицами, источниками и запретом Заказчика. Сводка цели и ограничений редактируема. Нельзя менять связи перетаскиванием. При изменении версии читать P14 для подсветки; при отсутствии исходного графа показывать только чат.

`200` → `{process_id:ID, revision:Rev, model:Model?, readiness:Readiness}`. Если черновика нет, `model:null` — не ошибка. `readiness` пересчитывается Backend по сохранённой версии. P7 отдаёт XML именно для `model.version_id`.

| `Model` | Тип и правила |
|---|---|
| `version_id`, `confirmed` | `ID`, `boolean`. Подтверждение маршрута не означает полноты чисел. |
| `nodes` | `{id:BpmnId, kind:start / end / task / xor / and / other, label:Text, lane:Text?}[]`. `other` виден, но требует решения до расчёта. |
| `edges` | `{id:BpmnId, from:BpmnId, to:BpmnId, label:Text?}[]`, ссылки на `nodes`. Это индекс для карточек, геометрия и разметка — P7. |
| `facts` | `Fact[]` по схеме ниже. Включает неизвестные, спорные и подтверждённые характеристики. |
| `intent` | `{objective_text:Text?, limits_text:Text[], locked_node_ids:BpmnId[], coverage_decision:pending / minimum / declined}`. Пожелания на языке человека и прямые запреты. Не включать в этот массив блокировки, выставленные системой. |
| `mode`, `horizon_minutes`, `arrival_count` | `single_case / scheduled_flow`, `Decimal?`, `integer?`. Для `single_case` оба числа `null`. В режиме окна отражают утверждённые данные либо пропуски. |
| `assumptions` | `{id:ID, text:Text, accepted:boolean}[]` — существенные упрощения с явным решением человека. |

`Fact` = `{fact_id:ID, node_id:BpmnId?, label:Text, value:Text?, unit:Text?, status:known / unknown / disputed / estimate, sources:Source[]}`. Значение — строка на языке Заказчика; число передаётся строкой с отдельной единицей. `unknown` или `disputed` → `value:null`. Явный `"0"` допустим. `node_id:null` — характеристика процесса. `Source` = `{kind:message / manual / import, ref:ID, excerpt:Text?}`; для сообщения `ref` равен `message_id`, для ввода или импорта — ID источника на сервере. При противоречии показать обе версии из `sources`, а не выбирать последнюю. Не давать источники Исполнителю.

`Readiness` = `{can_confirm:boolean, can_prepare:boolean, can_calculate:boolean, issues:Issue[]}`. Первое — маршрут можно подтвердить, второе — подтверждённую модель можно отдать на подготовку, третье — подготовлена и проверена числовая постановка. Эти поля объясняют готовность, а наличие команды решает P3. Отдельной кнопки запуска вычислителя из браузера нет.

**Обязательное обсуждение охвата.** Агент объясняет на языке процесса разницу между качеством выданных результатов и долей заявок с выдачей, предлагает минимум последней и просит явный ответ. `pending` — ещё нет решения; можно передать подтверждённый маршрут, но до оптимизации уточнить в D2/D3. `minimum` требует явного предела в `limits_text` и затем соответствующего `issue_probability` в D5. `declined` означает явное решение не вводить дополнительный порог. Не считать молчание отказом. Пояснение и ответ остаются в диалоге. При изменении намерения заново проверить его согласованность.

Пример: маршрут подтверждён, Заказчик явно не ввёл минимум, стоимость проверки пока неизвестна. Схема и значения ниже — демонстрационная модель, не запуск расчётного движка.

```json
{
  "process_id":"p1","revision":6,
  "model":{
    "version_id":"v3","confirmed":true,
    "nodes":[
      {"id":"Start","kind":"start","label":"Заявка получена","lane":null},
      {"id":"Check","kind":"task","label":"Проверить реквизиты","lane":"Бухгалтер"},
      {"id":"Send","kind":"task","label":"Отправить счёт","lane":"Менеджер"},
      {"id":"End","kind":"end","label":"Счёт отправлен","lane":null}
    ],
    "edges":[{"id":"e1","from":"Start","to":"Check","label":null},{"id":"e2","from":"Check","to":"Send","label":null},{"id":"e3","from":"Send","to":"End","label":null}],
    "facts":[{"fact_id":"f1","node_id":"Check","label":"Стоимость одной проверки","value":null,"unit":"RUB","status":"unknown","sources":[]}],
    "intent":{"objective_text":"Сократить среднее время до отправки счёта","limits_text":["Не дороже 12 рублей за счёт"],"locked_node_ids":[],"coverage_decision":"declined"},
    "mode":"single_case","horizon_minutes":null,"arrival_count":null,"assumptions":[]
  },
  "readiness":{"can_confirm":false,"can_prepare":true,"can_calculate":false,"issues":[{"code":"MISSING_COST","message":"Уточните стоимость проверки.","node_id":"Check","field":"facts.f1.value","scope":"calculate"}]}
}
```

<a id="p7"></a>
## P7 · GET /processes/{process_id}/versions/{version_id}/bpmn

`200 application/xml; charset=utf-8` — BPMN XML со стабильными ID, связями и разметкой для просмотра этой версии, не JSON и не путь на диске. Режим показа — без выполнения встроенного содержимого и загрузки внешних ресурсов. Выделение `Check` открывает соответствующие факты P6. Не отображать прежний XML при смене версии; при `409 MODEL_NOT_READY` оставить карточки и обновить P6. Недоступная или чужая версия — `404`. Самостоятельная запись XML из браузера в MVP не предлагается.

<a id="p8"></a>
## P8 · PATCH /processes/{process_id}/model

**Правка карточек.** `base_revision:Rev`, `version_id:ID`, `changes:Change[]` (минимум один). Одна атомарная правка: при ошибке не применять ни одной части. Состав `Change` зависит от `kind`:

| `kind` | Остальные поля |
|---|---|
| `fact` | `fact_id:ID`, `value:Text?`, `unit:Text?`, `status:known / estimate / unknown`. Для `unknown` только `null` в значении. Источник фиксирует Backend. |
| `node` | `node_id:BpmnId`, хотя бы одно из `label?:Text`, `lane?:Text`. Смена исполнителя сохраняет ID и требует перепроверки ресурса. |
| `intent` | `objective_text:Text?`, `limits_text:Text[]`, `locked_node_ids:BpmnId[]`, `coverage_decision:pending / minimum / declined` — полная замена намерения человека. Не снимать запреты по ответу модели. |
| `mode` | `mode:single_case / scheduled_flow`; при переходе в режим окна обязательно `horizon_minutes:Decimal` больше нуля. Расписание — через интервью или P11–P12. |

```json
{"base_revision":4,"version_id":"v2","changes":[{"kind":"intent","objective_text":"Сократить среднее время до отправки счёта","limits_text":["Не дороже 12 рублей за счёт"],"locked_node_ids":[],"coverage_decision":"declined"}]}
```

`200 ModelChange` = `{process_id:ID, revision:Rev, version_id:ID, confirmed:boolean}`. Новое содержание → новая версия без подтверждения, затем P6–P7. Изменения маршрута, добавление и разделение шагов идут текстом через P5 с повторным просмотром. `422 UNKNOWN_FACT / NODE_NOT_IN_VERSION / INVALID_UNIT` — исправить карточку. `409` — сохранить ввод и перечитать P3/P6.

```json
{"process_id":"p1","revision":5,"version_id":"v3","confirmed":false}
```

<a id="p9"></a>
## P9 · POST /processes/{process_id}/confirmations

Вход: `base_revision:Rev`, `version_id:ID`, `accepted_assumption_ids:ID[]` — полный набор принятых существенных допущений показанной версии, без молчаливого согласия. `200 ModelChange` с `confirmed:true`. Подтверждает эту схему, не создаёт диагностику. Неподтверждённое существенное упрощение или разрыв маршрута — `422 ROUTE_NOT_READY` с `issues`. Пропуск только `scope=calculate` не блокирует P9 и [D1](03_DIAGNOSTICS.md#d1).

```json
{"base_revision":5,"version_id":"v3","accepted_assumption_ids":[]}
```

```json
{"process_id":"p1","revision":6,"version_id":"v3","confirmed":true}
```

<a id="p10"></a>
## P10 · POST /processes/{process_id}/revisions

**«Вернуться к схеме».** Вход: `base_revision:Rev`, `version_id:ID`. Только при `revise_model`. `201 ModelChange` с новым ID, `confirmed:false`. Ранее переданная версия неизменна. До публикации открывается новый черновик (`stage=interview`, `diagnosis_id=null` в P3), связанная прежняя диагностика становится `superseded` для новых действий, старый отчёт не смешивается с новым. Поздний результат не заменяет новую схему. Предложение для MVP: после публикации — `409 ALREADY_PUBLISHED`, порядок создания другой задачи вне этой редакции. Перед действием предупредить, что потребуется повторная передача.

Отдельная ветка примера: Заказчик решил уточнить подтверждённую схему вместо D1.

```json
{"base_revision":6,"version_id":"v3"}
```

```json
{"process_id":"p1","revision":7,"version_id":"v4","confirmed":false}
```

## Необязательный импорт нагрузки · отдельная поставка на согласование

Для первой демонстрации достаточно ответов в интервью. Ниже — только если команда берёт CSV из исходного ТЗ, не обязательная зависимость остальных экранов.

<a id="p11"></a>
## P11 · POST /processes/{process_id}/arrival-previews

При `edit_model` в режиме окна. `multipart/form-data`: `file` CSV UTF-8 с заголовками, разделитель запятая, предлагаемый предел 5 МБ; `version_id:ID`, `base_revision` десятичной записью целого, `case_column:Text`, `time_column:Text`, `timezone:Text` (например, `Europe/Moscow`), `window_start:Time`. Столбец времени принимает `2026-12-13T10:00:00Z` или локальную запись `2026-12-13T13:00:00`. Для времени без смещения применяется выбранная зона. `201` → `{preview_id:ID, version_id:ID, unique_count:integer, duplicate_count:integer, outside_count:integer, issues:Issue[], can_apply:boolean}`. Предпросмотр не меняет модель. Дубли ID не путать с разными заявками в одну минуту. Интервал от начала включительно до конца исключительно. Предложение: при дублях ID, неразбираемых строках или выходе за окно не применять автоматически. `422 CSV_INVALID` — объяснить ошибку, разрешить другой файл.

Отдельный пример P11–P12: `process_id=p_window`, `version_id=wv1`, `base_revision=3`, `case_column=case_id`, `time_column=arrived_at`, `timezone=Europe/Moscow`, `window_start=2026-12-13T10:00:00Z`. В файле две разные заявки, пришедшие в момент начала окна.

```json
{"preview_id":"preview1","version_id":"wv1","unique_count":2,"duplicate_count":0,"outside_count":0,"issues":[],"can_apply":true}
```

<a id="p12"></a>
## P12 · POST /processes/{process_id}/arrivals

После явного подтверждения предпросмотра: `base_revision:Rev`, `version_id:ID`, `preview_id:ID`. `200 ModelChange`: новая версия с расписанием, без повторного ввода остальных сведений. Устаревший просмотр — `409 PREVIEW_STALE` → повторить P11. Чужой — `404`. Если `can_apply=false` — `422 CSV_INVALID`. Значения времени и единицы преобразует Backend, не клиент.

```json
{"base_revision":3,"version_id":"wv1","preview_id":"preview1"}
```

```json
{"process_id":"p_window","revision":4,"version_id":"wv2","confirmed":false}
```

<a id="p13"></a>
## P13 · PATCH /processes/{process_id}

При `rename_process`: `{base_revision:Rev,title:Text}` до 160 символов. `200 Process` (P3), ревизия растёт, `version_id` сохраняется; название в каталоге не меняется. Пример: `p1`, «Счета филиала» → то же название в P1. `409 REVISION_CONFLICT` → сохранить текст и перечитать P3. Дополнительная возможность черновика.

<a id="p14"></a>
## P14 · GET /processes/{process_id}/changes

Без тела. `200` → `{revision:Rev, version_id:ID?, added:BpmnId[], pending:ChangeProposal?}`. `added` — новые узлы и связи последней применённой правки этой версии. `ChangeProposal` = `{change_id:ID,summary:Text,remove:BpmnId[],add_labels:Text[]}`. `remove` указывает элементы текущего снимка, `add_labels` объясняет, что появится взамен. При отсутствии предложения `pending:null`. Показать заметный список «Было → станет» без изменения действующего XML. `404` → не показывать чужую историю.

Пример отдельной ветки: вставка удаляет существующее ребро, значит даже при одном новом шаге требуется подтверждение. Чистое дополнение без удаления/замены существующих элементов применяется автоматически, с подсветкой. При замене существующего шага требуется согласие даже при сохранении его ID.

```json
{"revision":4,"version_id":"v2","added":["Send"],"pending":{"change_id":"ch1","summary":"Вставить сверку перед отправкой","remove":["e2"],"add_labels":["Сверка","Проверка → Сверка","Сверка → Отправка"]}}
```

<a id="p15"></a>
## P15 · POST /processes/{process_id}/changes/{change_id}/accept

При `accept_change` передать `base_revision:Rev, version_id:ID`. Сервер проверяет предложение и исходную версию. `200 ModelChange` (P8): применить изменения одной правкой, новый снимок нужно подтвердить. Обновить P3/P6/P7/P14. `409 CHANGE_STALE` → перечитать P14, не решать за человека по новой версии.

Альтернативный исход для `ch1`:

```json
{"base_revision":4,"version_id":"v2"}
```

```json
{"process_id":"p1","revision":5,"version_id":"v3","confirmed":false}
```

<a id="p16"></a>
## P16 · POST /processes/{process_id}/changes/{change_id}/reject

При `reject_change` передать `base_revision:Rev, version_id:ID`. Сервер проверяет предложение и исходную версию. `200 ModelChange` (P8): оставить прежние узлы, связи и ID версии, закрыть предложение. Обновить P3/P6/P7/P14. `409 CHANGE_STALE` → перечитать P14, не решать за человека по новой версии.

Альтернативный исход для `ch1`:

```json
{"base_revision":4,"version_id":"v2"}
```

```json
{"process_id":"p1","revision":5,"version_id":"v2","confirmed":false}
```

<a id="p17"></a>
## P17 · GET /processes/{process_id}/versions

`cursor?`, `limit?` → `200 Page<VersionRef>`. `VersionRef` = `{version_id:ID,created_at:Time,current:boolean,confirmed:boolean,diagnoses:ArchiveRef[]}`. `ArchiveRef` = `{diagnosis_id:ID,report_id:ID?,superseded:boolean}`. Открыть P18 и P7, сохранённый результат — D5. История не разрешает возобновление заменённого расчёта. `409 CURSOR_EXPIRED` → первая страница.

```json
{"items":[{"version_id":"v3","created_at":"2026-12-13T10:03:00Z","current":true,"confirmed":true,"diagnoses":[{"diagnosis_id":"d1","report_id":"r1","superseded":false}]}],"next_cursor":null}
```

<a id="p18"></a>
## P18 · GET /processes/{process_id}/versions/{version_id}

Проверить принадлежность обеих ссылок. `200 {version:VersionRef,model:Model}` по P17 и P6. Пример: `p1/v3` → модель с `Check` и `Send`, к ней P7 с `v3`. Пометить неактуальную, показывать её собственные факты, без кнопок изменения и передачи. Чужой снимок → `404`, не заменять текущим.
