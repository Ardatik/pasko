"""S1–S3 HTTP adapter for an in-process sandbox, mounted by the owning Backend.

make_app is used only by an isolated test application in SBX-01. No public T4 route.
"""

import json
from secrets import token_hex

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from sandbox.core import Sandbox, SandboxError


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def make_app(box: Sandbox) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(SandboxError)
    async def sandbox_error(request: Request, error: SandboxError):
        return JSONResponse(
            status_code=error.status,
            content={
                "error": {
                    "code": error.code,
                    "message": "Запрос не выполнен.",
                    "request_id": "req" + token_hex(8),
                }
            },
            headers={"Cache-Control": "no-store"},
        )

    def no_store(value):
        return JSONResponse(content=value, headers={"Cache-Control": "no-store"})

    def unique_header(request: Request, name: str):
        values = [
            value.decode("latin1")
            for key, value in request.scope["headers"]
            if key.lower() == name.lower().encode("ascii")
        ]
        if len(values) != 1:
            raise SandboxError(400, "INVALID_REQUEST")
        return values[0]

    def token(request: Request):
        # Never put a credential in the query, body, exception or access log.
        values = [
            value.decode("latin1")
            for key, value in request.scope["headers"]
            if key.lower() == b"authorization"
        ]
        if len(values) != 1:
            raise SandboxError(401, "ATTEMPT_TOKEN_INVALID")
        header = values[0]
        if (
            not header.startswith("Bearer ")
            or header.count(" ") != 1
            or len(header) <= 7
        ):
            raise SandboxError(401, "ATTEMPT_TOKEN_INVALID")
        return header[7:]

    @app.get("/info")
    async def info(request: Request):
        if await request.body():
            raise SandboxError(400, "INVALID_REQUEST")
        keys = [key for key, _ in request.query_params.multi_items()]
        if keys not in (
            ["task_id"],
            ["task_id", "schema_version"],
            ["schema_version", "task_id"],
        ):
            raise SandboxError(400, "INVALID_REQUEST")
        return no_store(
            box.info(
                request.query_params["task_id"],
                request.query_params.get("schema_version"),
            )
        )

    @app.get("/input")
    async def input_job(request: Request):
        if request.url.query or await request.body():
            raise SandboxError(400, "INVALID_REQUEST")
        secret = token(request)
        request_id = unique_header(request, "input-request-id")
        return no_store(box.input(secret, request_id))

    @app.post("/output")
    async def output(request: Request):
        if request.url.query:
            raise SandboxError(400, "INVALID_REQUEST")
        secret = token(request)
        content_type = unique_header(request, "content-type")
        if content_type.split(";", 1)[0].strip().lower() != "application/json":
            raise SandboxError(415, "UNSUPPORTED_MEDIA")
        raw = await request.body()
        if len(raw) > 1024 * 1024:
            raise SandboxError(413, "PAYLOAD_TOO_LARGE")
        try:
            body = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_pairs,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
            )
        except (ValueError, UnicodeDecodeError):
            raise SandboxError(400, "INVALID_REQUEST") from None
        if not isinstance(body, dict):
            raise SandboxError(400, "INVALID_REQUEST")
        return no_store(box.output(secret, body))

    return app
