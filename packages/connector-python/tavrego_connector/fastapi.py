"""Mount synchronous connector callbacks without blocking the ASGI event loop."""
from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from .jsondata import MAX_BYTES
from .postgres import Connector, error


def router(connector: Connector) -> APIRouter:
    routes = APIRouter()

    @routes.api_route("/connector/{endpoint}", include_in_schema=False,
                      methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
    async def dispatch(request: Request, endpoint: str):
        def reply(result):
            status, body = result
            return Response(body, status, {"Cache-Control": "no-store"}, media_type="application/json")

        keys = request.headers.getlist("x-connector-key")
        key = keys[0] if len(keys) == 1 else ""
        rejection = connector.reject(key, endpoint, request.method)
        if rejection:
            return reply(rejection)
        body = bytearray()
        if request.method == "POST":
            try:
                async for chunk in request.stream():
                    if len(body) + len(chunk) > MAX_BYTES:
                        return reply(error(413))
                    body.extend(chunk)
            except ClientDisconnect:
                return reply(error(400))
        credentials = request.headers.getlist("authorization")
        credential = credentials[0] if len(credentials) == 1 else ""
        return reply(await run_in_threadpool(connector.handle, key, endpoint, request.method, credential, bytes(body)))

    return routes
