# ПасКО · локальный analyst (T1)

Из `agent_services/`, с Python 3.12 и `uv` (проверено на 0.9.7):

```sh
uv sync --locked --python 3.12
uv run --locked --offline python -m app
uv run --locked --offline pytest -q
uv run --locked --offline ruff check .
uv run --locked --offline ruff format --check .
```

Сеть может понадобиться для первой установки. Для демо не нужны ключи, БД или сервер.
На синтетических репликах «Предлагаю пятницу» и «Пока не утверждаем» ожидается:

```text
Пятница предложена, срок не утверждён.
```

Это **заданный тестовый ответ**, а не заключение модели. Тесты независимо проверяют
инструкции и данные, пришедшие провайдеру. `Agents.run` — локальный вызов, не HTTP
и не замена формата [CONTRACT.md](CONTRACT.md). Используйте только синтетические данные.

```python
from app.providers import FakeProvider
from app.registry import Agents

provider = FakeProvider("Решение не подтверждено.")
answer = Agents(provider).run("analyst", dialogue=["Возможно, четверг?"])
assert answer.text == "Решение не подтверждено."
assert answer.metadata.agent_id == "analyst"
```

- `app/registry.py` проверяет регистрации при старте. Код без нормализации выбирает
  внешний граф и логическую задачу; неизвестный и внутренний дают `UNKNOWN_AGENT`.
- `app/prompt_manager.py` загружает весь [комплект](prompts/README.md) один раз при
  создании `Agents`. Нужен непустой список непустых строк `dialogue`, без лишних полей.
  Реплики идут отдельно от `system`. При ошибке данных вызова модели нет.
- `app/analyst.py`: LangGraph `START → analyze → END`, без инструментов и повторов.
  `FakeProvider(TimeoutError())` даёт `RuntimeError` с `PROVIDER_UNAVAILABLE`;
  `FakeProvider(None)` и пустая строка — `ValueError` с `INVALID_AGENT_RESULT`.
- `answer.metadata` содержит код, модель, версию состояния, имена и версии фрагментов.
  `provider.calls` держит тестовые запросы только в памяти для проверок; не журналируйте их.
  Трассировка LangSmith на время вызова выключена. Содержание ответа на истинность не проверяется.
