"""Mount on the host's UI v1 router. No application, credentials or fixtures here."""

import json
import sqlite3

from fastapi import APIRouter, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from .model import ID, Refusal, Selection


def invalid_request():
    return Refusal(
        400, "BAD_REQUEST", "Неверный формат запроса или обязательного заголовка."
    )


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise invalid_request()
    return obj


def response(status, body):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def publication_router(store, resolve_actor):
    """resolve_actor(request, *, write) verifies session, and CSRF/origin for writes.

    Return a trusted Actor or raise Refusal. Never derive identity from the JSON body.
    """
    router = APIRouter()

    async def dispatch(request, target, operation, *, write=False):
        try:
            actor = await resolve_actor(request, write=write)
            if actor is None:
                raise Refusal(401, "SESSION_REQUIRED", "Войдите в кабинет.")
            if not ID.fullmatch(target) or request.url.query:
                raise invalid_request()
            args = [actor, target]
            if write:
                keys = request.headers.getlist("Idempotency-Key")
                if len(keys) != 1 or not ID.fullmatch(keys[0]):
                    raise invalid_request()
                if (
                    request.headers.get("content-type", "")
                    .partition(";")[0]
                    .strip()
                    .lower()
                    != "application/json"
                ):
                    raise Refusal(415, "UNSUPPORTED_MEDIA", "Ожидается JSON.")
                try:
                    obj = json.loads(
                        (await request.body()).decode("utf-8"),
                        object_pairs_hook=unique_fields,
                    )
                    selection = Selection.model_validate(obj)
                except ValidationError:
                    raise Refusal(
                        422, "VALIDATION_FAILED", "Проверьте поля выбора PRD."
                    ) from None
                except (ValueError, RecursionError):
                    raise invalid_request() from None
                args += [keys[0], selection]
            elif await request.body():
                raise invalid_request()
            return response(*await run_in_threadpool(operation, *args))
        except Refusal as exc:
            return response(exc.status, exc.body)
        except sqlite3.Error:
            # Transaction rolled back; do not disclose SQL/paths or claim publication.
            failure = Refusal(
                503, "TEMPORARILY_UNAVAILABLE", "Хранилище временно недоступно."
            )
            return response(failure.status, failure.body)

    @router.post("/diagnoses/{diagnosis_id}/publication")
    async def publish(request: Request, diagnosis_id: str):
        return await dispatch(request, diagnosis_id, store.publish, write=True)

    @router.get("/tasks/{task_id}")
    async def card(request: Request, task_id: str):
        return await dispatch(request, task_id, store.card)

    @router.get("/commands/{key}")
    async def receipt(request: Request, key: str):
        return await dispatch(request, key, store.receipt)

    return router
