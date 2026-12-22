"""Application factory: lifecycle, request guard, error responses, MCP and the frontend's files."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from app import __version__
from app.api import api_router
from app.api.deps import max_upload_bytes, payload_too_large
from app.db import Database
from app.errors import ApiError
from app.mcp.server import build_mcp_server
from app.services.backup import database_lock
from app.services.web.allowlist import active_db_allowlist
from app.services.web.browser import BrowserRenderer
from app.services.web.fetcher import SafeFetcher
from app.services.web.monitors import MonitorScheduler
from app.settings import REPO_ROOT, Settings, load_settings

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})
"""Host names a request may carry; anything else is another site talking to this machine."""
DEV_ORIGINS = frozenset({"http://localhost:5173", "http://127.0.0.1:5173"})
"""The Vite development server, allowed to write across origins."""
DESKTOP_ORIGINS = frozenset(
    {"http://tauri.localhost", "https://tauri.localhost", "tauri://localhost"}
)
"""Packaged Tauri 2 local desktop webview origins allowed to call the loopback backend."""
_DESKTOP_EXPOSE_HEADERS = (
    "Content-Disposition, X-BookmarkFlow-Original-URL-Missing, "
    "X-BookmarkFlow-Exported, X-BookmarkFlow-Skipped"
)
WRITING_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})
_BRACKETED_HOST = re.compile(r"\[[^\]]+\](?::\d+)?")
"""``[IPv6]`` or ``[IPv6]:port``, the one form of a host name that may hold colons."""

BODY_SLACK_BYTES = 64 * 1024
# A request is a little larger than the files it carries (multipart framing), so only a body
# over the limit by this much is refused unread; the exact limit is applied to the file sizes.
DEFAULT_STATIC_DIR = REPO_ROOT / "frontend" / "dist"
NOT_BUILT_HINT = (
    "前端还没有构建：请在 frontend 目录执行 npm install 和 npm run build，然后重新启动后端。"
)

_HTTP_PROBLEMS = {
    400: ("bad_request", "请求不合法"),
    404: ("not_found", "请求的内容不存在"),
    405: ("method_not_allowed", "这个地址不支持该请求方法"),
}
"""Statuses the framework raises on its own, and the code and message each one gets."""
_LOCATION_NAMES = {
    "body": "请求体",
    "query": "查询参数",
    "path": "路径参数",
    "header": "请求头",
    "cookie": "Cookie",
}
_PLAIN_PROBLEMS = {
    "missing": "缺少必填项",
    "int_parsing": "必须是整数",
    "int_type": "必须是整数",
    "int_from_float": "必须是整数",
    "string_type": "必须是文本",
    "string_too_short": "内容太短",
    "string_too_long": "内容太长",
    "list_type": "必须是列表",
    "bool_type": "必须是布尔值",
    "bool_parsing": "必须是布尔值",
    "model_type": "必须是对象",
    "dict_type": "必须是对象",
    "json_invalid": "不是合法的 JSON",
}
_BOUND_PROBLEMS = {
    "greater_than_equal": ("不能小于", "ge"),
    "less_than_equal": ("不能大于", "le"),
    "greater_than": ("必须大于", "gt"),
    "less_than": ("必须小于", "lt"),
}


# ------------------------------------------------------------------ request guard


class RequestGuardMiddleware:
    """ASGI middleware around the whole application, the mounted MCP application included.

    It refuses what a foreign page would send: a ``Host`` that is not this machine (a DNS
    rebinding attack reaches the service under its own domain name), a write from another
    origin, and a body that is far over the upload limit before it is read.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            problem = guard_problem(scope["method"], headers, self.settings)
            if problem is not None:
                await error_response(problem)(scope, receive, send)
                return
            origin = headers.get("origin")
            if origin is not None and origin.lower() in DESKTOP_ORIGINS:
                if scope["method"] == "OPTIONS":
                    resp = Response(
                        status_code=204,
                        headers={
                            "Access-Control-Allow-Origin": origin,
                            "Access-Control-Allow-Methods": (
                                "GET, POST, PATCH, PUT, DELETE, OPTIONS"
                            ),
                            "Access-Control-Allow-Headers": "Content-Type, Accept",
                            "Access-Control-Expose-Headers": _DESKTOP_EXPOSE_HEADERS,
                            "Vary": "Origin",
                        },
                    )
                    await resp(scope, receive, send)
                    return

                async def send_with_cors(message: dict[str, Any]) -> None:
                    if message["type"] == "http.response.start":
                        raw_headers = list(message.get("headers", []))
                        raw_headers.extend(
                            [
                                (b"access-control-allow-origin", origin.encode("latin-1")),
                                (
                                    b"access-control-expose-headers",
                                    _DESKTOP_EXPOSE_HEADERS.encode("latin-1"),
                                ),
                                (b"vary", b"Origin"),
                            ]
                        )
                        message = {**message, "headers": raw_headers}
                    await send(message)

                await self.app(scope, receive, send_with_cors)
                return
        await self.app(scope, receive, send)


def guard_problem(method: str, headers: Headers, settings: Settings) -> ApiError | None:
    """Why a request is refused, or ``None`` when it may go on to the application."""
    host = headers.get("host")
    if host is None:
        return ApiError(400, "missing_host", "请求缺少 Host 头")
    if hostname_of(host) not in LOCAL_HOSTS:
        return ApiError(
            403, "invalid_host", f"不允许的 Host：{host}，请通过 localhost 或 127.0.0.1 访问"
        )
    origin = headers.get("origin")
    if origin is not None and method in WRITING_METHODS and not _origin_allowed(origin, host):
        return ApiError(403, "invalid_origin", f"不允许的来源：{origin}")
    length = headers.get("content-length", "")
    if length.isdigit() and int(length) > max_upload_bytes(settings) + BODY_SLACK_BYTES:
        return payload_too_large(settings, int(length))
    return None


def hostname_of(host: str) -> str:
    """The name in a ``Host`` header, without its port and in lower case.

    A value that is not ``name``, ``name:port``, ``[IPv6]`` or ``[IPv6]:port`` is returned as it
    is, so it never passes as a local name.
    """
    value = host.strip().lower()
    if value.count(":") == 1:
        name, _, port = value.partition(":")
        if port.isdigit():
            return name
    if _BRACKETED_HOST.fullmatch(value):
        return value[: value.index("]") + 1]
    return value


def _origin_allowed(origin: str, host: str) -> bool:
    """Whether a write from ``origin`` may pass: dev server, Tauri desktop shell, or host itself."""
    lower = origin.lower()
    return lower in DEV_ORIGINS or lower in DESKTOP_ORIGINS or lower == f"http://{host.lower()}"


# ---------------------------------------------------------------- error responses


def error_response(error: ApiError) -> JSONResponse:
    """The body every error shares: ``{"detail": {"code": ..., "message": ...}}``."""
    return JSONResponse(status_code=error.status_code, content={"detail": error.detail()})


def not_found_response(request: Request) -> JSONResponse:
    """The answer to an address that no endpoint owns."""
    return error_response(ApiError(404, "not_found", f"请求的内容不存在：{request.url.path}"))


async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return error_response(exc)


async def unhandled_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
    """A failure no endpoint expected: the client gets the common error shape, nothing private.

    The server error middleware sends this response and then raises the exception again, so the
    traceback still reaches the log.
    """
    return error_response(ApiError(500, "internal_error", "服务器内部错误，详情见后台日志"))


async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """What the framework raises by itself: an unknown address, an unsupported method."""
    if exc.status_code == 404:
        return not_found_response(request)
    code, message = _HTTP_PROBLEMS.get(exc.status_code, (f"http_{exc.status_code}", "请求失败"))
    body = {"detail": {"code": code, "message": message}}
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)


async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = cast(list[dict[str, Any]], exc.errors())
    return JSONResponse(
        status_code=422,
        content={
            "detail": {"code": "validation_error", "message": describe_validation_errors(errors)}
        },
    )


def describe_validation_errors(errors: list[dict[str, Any]]) -> str:
    """One Chinese sentence that names every invalid field.

    It reads, for example, ``请求参数不合法：查询参数 limit 不能大于 500；请求体.targets[0].profile
    缺少必填项``.
    """
    parts = []
    for error in errors:
        kind = str(error.get("type", ""))
        context = error.get("ctx") or {}
        if kind in _BOUND_PROBLEMS:
            lead, key = _BOUND_PROBLEMS[kind]
            problem = f"{lead} {context.get(key)}"
        elif kind == "value_error":
            problem = str(error.get("msg", "")).removeprefix("Value error, ")
        else:
            problem = _PLAIN_PROBLEMS.get(kind, str(error.get("msg", "不合法")))
        loc = cast(tuple[int | str, ...], error.get("loc", ()))
        parts.append(f"{_locate(loc, bare=kind == 'json_invalid')} {problem}")
    return "请求参数不合法：" + "；".join(parts)


def _locate(loc: tuple[int | str, ...], bare: bool = False) -> str:
    """Where the invalid value sits: ``查询参数 limit`` or ``请求体.targets[0].profile``.

    ``bare`` names the place only, for an error that concerns the whole body.
    """
    place = _LOCATION_NAMES.get(str(loc[0]), str(loc[0]))
    steps = (
        ""
        if bare
        else "".join(f"[{step}]" if isinstance(step, int) else f".{step}" for step in loc[1:])
    )
    return f"{place}{steps}" if loc[0] == "body" else f"{place} {steps.removeprefix('.')}"


# ---------------------------------------------------------------- application factory


def create_app(
    data_dir: Path | None = None,
    settings: Settings | None = None,
    static_dir: Path | None = None,
) -> FastAPI:
    """Build an application over the database in ``settings.data_dir``.

    Building touches no database: the schema is created or checked when the application starts,
    so an old database surfaces as a startup failure, not as an import error. An application is
    started once; tests build a new one for each.

    Args:
        data_dir: Directory of the database, overriding ``settings.data_dir``.
        settings: Runtime settings; read from the process environment when omitted.
        static_dir: Directory of the built frontend; ``frontend/dist`` of the repository by default.
    """
    if settings is None:
        settings = load_settings()
    if data_dir is not None:
        settings = replace(settings, data_dir=Path(data_dir))
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    fetcher = SafeFetcher(
        allowed_urls=settings.allowed_fetch_urls,
        extra_allowlist_provider=lambda: active_db_allowlist(db),
        proxy_url=settings.fetch_proxy_url,
        timeout_seconds=settings.fetch_timeout_seconds,
        max_concurrency=settings.fetch_max_concurrency,
    )
    browser_renderer = BrowserRenderer(fetcher)
    mcp = build_mcp_server(db)
    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        scheduler: MonitorScheduler | None = None
        with database_lock(db.path):
            db.init_schema()
            if settings.insights_enabled and settings.monitor_scheduler_enabled:
                scheduler = MonitorScheduler(
                    db,
                    lambda: cast(SafeFetcher, app_instance.state.fetcher),
                    renderer=lambda: app_instance.state.browser_renderer,
                    poll_interval_seconds=settings.monitor_poll_interval_seconds,
                )
                app_instance.state.monitor_scheduler = scheduler
                scheduler.start()
            try:
                async with mcp.session_manager.run():
                    yield
            finally:
                if scheduler is not None:
                    scheduler.stop()

    application = FastAPI(
        title="BookmarkFlow API",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        exception_handlers={
            ApiError: api_error_handler,
            RequestValidationError: validation_error_handler,
            StarletteHTTPException: http_error_handler,
            Exception: unhandled_error_handler,
        },
    )
    application.state.db = db
    application.state.settings = settings
    application.state.fetcher = fetcher
    application.state.browser_renderer = browser_renderer
    application.state.monitor_scheduler = None
    application.state.mcp = mcp
    application.add_middleware(RequestGuardMiddleware, settings=settings)

    application.include_router(api_router, prefix="/api")

    # An unknown address under /api or /agent must answer 404 JSON, not the page of the frontend,
    # so these come before its catch-all route. That route would also take the bare ``/agent``,
    # which the mount below does not match. Only GET and HEAD are taken, the two methods the
    # catch-all route takes as well; other methods fail with 405 on their own.
    for path in ("/api", "/api/{rest:path}", "/agent"):
        application.add_api_route(
            path,
            unknown_address,
            methods=["GET", "HEAD"],
            include_in_schema=False,
            name="not_found",
        )

    # The mounted application would answer its own plain-text "Not Found" page for addresses under
    # /agent; this makes them JSON like every other error.
    mcp_app.add_exception_handler(StarletteHTTPException, http_error_handler)
    application.mount("/agent", mcp_app, name="agent")

    static = Path(static_dir) if static_dir is not None else DEFAULT_STATIC_DIR
    application.state.static_dir = static
    if (static / "index.html").is_file():
        application.mount(
            "/assets", StaticFiles(directory=static / "assets", check_dir=False), name="assets"
        )
        application.add_api_route(
            "/{full_path:path}",
            frontend,
            methods=["GET"],
            include_in_schema=False,
            name="frontend",
        )
    else:
        application.add_api_route("/", frontend_not_built, methods=["GET"], name="frontend")

    return application


async def unknown_address(request: Request) -> JSONResponse:
    """Answer 404 under ``/api``, and for the bare ``/agent``: no endpoint owns the address."""
    return not_found_response(request)


async def frontend(request: Request) -> FileResponse:
    """Serve the entry page of the single-page application at any address of the site.

    The page is revalidated on every visit: its name never changes, while the script and the
    stylesheet it links to are named after their content and may change after a new build.
    """
    index = Path(request.app.state.static_dir) / "index.html"
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


async def frontend_not_built() -> dict[str, str]:
    """Say how to get the frontend instead of a bare 404."""
    return {"name": "BookmarkFlow", "frontend": "not_built", "hint": NOT_BUILT_HINT}


app = create_app()
"""The application of the running process, configured by the environment."""
