import asyncio
import json
import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from threading import Event
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .registry import Agent, Registry
from .runs import Run, RunError, Runs
from .text import AGENT_PATTERN, ID_PATTERN, is_visible_text
from .worker import Worker

URL = "/api/v1/runs"
ERRORS = {
    "FORBIDDEN": (403, "Клиенту запрещена операция."),
    "RATE_LIMITED": (429, "Превышен лимит запросов."),
    "INTERNAL_ERROR": (500, "Внутренняя ошибка сервиса."),
    "UNAVAILABLE": (503, "Сервис временно недоступен."),
    "INVALID_JSON": (400, "Некорректный JSON."),
    "INVALID_REQUEST": (422, "Некорректные поля запроса."),
    "UNSUPPORTED_MEDIA_TYPE": (415, "Требуется application/json в UTF-8."),
    "UNAUTHENTICATED": (401, "Требуется аутентификация сервиса."),
    "UNKNOWN_AGENT": (422, "Неизвестный или недоступный агент."),
    "NOT_FOUND": (404, "Запуск или источник не найден."),
    "RUN_CONFLICT": (409, "Идентификатор запуска уже связан с другой командой."),
    "SOURCE_MISMATCH": (409, "Команда не соответствует исходному сообщению."),
}


ID = Annotated[str, StringConstraints(strict=True, pattern=ID_PATTERN)]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: ID
    profile_id: ID
    dialog_id: ID
    message_id: ID
    agent_id: Annotated[str, StringConstraints(pattern=AGENT_PATTERN)]


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate key")
    return fields


def invalid_number(value: str) -> None:
    raise ValueError("invalid JSON number")


async def parse_command(request: Request) -> Command:
    types = request.headers.getlist("content-type")
    if len(types) != 1 or not re.fullmatch(
        r'application/json(?:[ \t]*;[ \t]*charset=(?:utf-8|"utf-8"))?',
        types[0].strip(" \t"),
        re.IGNORECASE | re.ASCII,
    ):
        raise RunError("UNSUPPORTED_MEDIA_TYPE")
    if request.query_params:
        raise RunError("INVALID_REQUEST")
    try:
        raw = (await request.body()).decode("utf-8")
        data = json.loads(raw, object_pairs_hook=unique_fields, parse_constant=invalid_number)
    except (ValueError, RecursionError):
        raise RunError("INVALID_JSON") from None
    try:
        return Command.model_validate(data)
    except ValidationError:
        raise RunError("INVALID_REQUEST") from None


async def check_query(request: Request) -> None:
    params = request.query_params
    if (
        set(params) != {"profile_id", "dialog_id"}
        or len(params.multi_items()) != 2
        or await request.body()
    ):
        raise RunError("INVALID_REQUEST")


FAILURES = {
    "STATE_MIGRATION_FAILED": "Не удалось привести сохранённые данные к новой структуре.",
    "PROVIDER_UNAVAILABLE": "Не удалось связаться с провайдером.",
    "INVALID_AGENT_RESULT": "Агент не вернул корректный результат.",
    "EXECUTION_FAILED": "Не удалось выполнить задание.",
}


class ErrorDetail(BaseModel):
    code: str = Field(json_schema_extra={"enum": list(ERRORS)})
    message: str


class RunFailure(ErrorDetail):
    code: str = Field(json_schema_extra={"enum": list(FAILURES)})


class RequestError(BaseModel):
    error: ErrorDetail


class Result(BaseModel):
    text: Annotated[str, StringConstraints(min_length=1)]


class RunView(BaseModel):
    """Для queued и running оба поля null. У succeeded заполнен только result,
    у failed — только error. Чтение failed возвращает HTTP 200.
    """

    run_id: ID
    status: Literal["queued", "running", "succeeded", "failed"]
    result: Result | None
    error: RunFailure | None


def present(run: Run) -> RunView:
    result = error = None
    if run.status == "succeeded":
        if not is_visible_text(run.result_text):
            raise RunError("INTERNAL_ERROR")
        result = Result(text=run.result_text)
    if run.status == "failed":
        code = run.error_code
        if not code or code not in FAILURES:
            raise RunError("INTERNAL_ERROR")
        error = RunFailure(code=code, message=FAILURES[code])
    return RunView(run_id=run.run_id, status=run.status, result=result, error=error)


def responses(*, post: bool) -> dict:
    no_store = {
        "Cache-Control": {"required": True, "schema": {"type": "string", "const": "no-store"}}
    }
    specs = {200: {"model": RunView, "description": "Текущий запуск", "headers": no_store}}
    if post:
        specs[202] = {
            "model": RunView,
            "description": "Задание сохранено: queued, result и error равны null",
            "headers": {
                **no_store,
                "Location": {
                    "required": True,
                    "schema": {"type": "string", "format": "uri-reference"},
                },
            },
        }
    for code, (status, _) in ERRORS.items():
        if not post and code in {
            "INVALID_JSON",
            "UNSUPPORTED_MEDIA_TYPE",
            "UNKNOWN_AGENT",
            "RUN_CONFLICT",
            "SOURCE_MISMATCH",
        }:
            continue
        if status in specs:
            specs[status]["description"] += " / " + code
        else:
            specs[status] = {"model": RequestError, "description": code, "headers": no_store}
    specs[401]["headers"] = {
        **no_store,
        "WWW-Authenticate": {"required": True, "schema": {"type": "string", "const": "Bearer"}},
    }
    return specs


def create_app(
    dsn: str,
    token: str,
    *,
    registrations: tuple[Agent, ...] | None = None,
    worker: Worker | None = None,
) -> FastAPI:
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("Missing AI_DATABASE_URL")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token):
        raise ValueError("Missing or invalid AI_SERVICE_TOKEN")

    async def authorize(
        request: Request,
        bearer: Annotated[
            HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
        ],
    ) -> None:
        if (
            len(request.headers.getlist("authorization")) != 1
            or bearer is None
            or not secrets.compare_digest(bearer.credentials.encode(), token.encode())
        ):
            raise RunError("UNAUTHENTICATED")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if worker is None:
            yield
            return
        await asyncio.to_thread(worker.jobs.check_setup, dsn)
        stop = Event()
        task = asyncio.create_task(asyncio.to_thread(worker.serve, stop))
        try:
            yield
        finally:
            stop.set()
            await task

    app = FastAPI(openapi_url=None, dependencies=[Depends(authorize)], lifespan=lifespan)
    if worker is not None:
        if registrations is not None:
            raise ValueError("Set registrations on the worker registry only")
        registry = worker.registry
    else:
        registry = Registry() if registrations is None else Registry(registrations)
    runs = Runs(dsn, registry)

    @app.exception_handler(RunError)
    async def refusal(request: Request, exc: RunError):
        code = str(exc)
        status, message = ERRORS[code]
        headers = {"Cache-Control": "no-store"}
        if status == 401:
            headers["WWW-Authenticate"] = "Bearer"
        body = RequestError(error=ErrorDetail(code=code, message=message))
        return JSONResponse(body.model_dump(), status_code=status, headers=headers)

    @app.middleware("http")
    async def safe_failure(request: Request, call_next):
        # Starlette re-raises unhandled errors to the server even after a 500 handler.
        try:
            return await call_next(request)
        except Exception as exc:
            logging.getLogger(__name__).error("INTERNAL_ERROR: %s", type(exc).__name__)
            return await refusal(request, RunError("INTERNAL_ERROR"))

    @app.exception_handler(psycopg.Error)
    async def database_failure(request: Request, exc: psycopg.Error):
        code = "UNAVAILABLE" if isinstance(exc, psycopg.OperationalError) else "INTERNAL_ERROR"
        return await refusal(request, RunError(code))

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, exc: RequestValidationError):
        return await refusal(request, RunError("INVALID_REQUEST"))

    @app.post(
        URL,
        status_code=202,
        responses=responses(post=True),
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": Command.model_json_schema()}},
            }
        },
    )
    def post(command: Annotated[Command, Depends(parse_command)], response: Response) -> RunView:
        run, created = runs.accept(**command.model_dump())
        response.headers["Cache-Control"] = "no-store"
        if created:
            response.headers["Location"] = (
                f"{URL}/{run.run_id}?profile_id={command.profile_id}&dialog_id={command.dialog_id}"
            )
        else:
            response.status_code = 200
        return present(run)

    @app.get(
        URL + "/{run_id}", dependencies=[Depends(check_query)], responses=responses(post=False)
    )
    def get(run_id: ID, profile_id: ID, dialog_id: ID, response: Response) -> RunView:
        response.headers["Cache-Control"] = "no-store"
        return present(runs.get(run_id, profile_id, dialog_id))

    return app


def from_env() -> FastAPI:
    return create_app(
        os.environ.get("AI_DATABASE_URL", ""),
        os.environ.get("AI_SERVICE_TOKEN", ""),
        worker=Worker.from_env(),
    )
