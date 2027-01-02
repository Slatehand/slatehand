from __future__ import annotations

import asyncio
import gzip
import json
import re
import threading
import time
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, BinaryIO, Protocol
from urllib.parse import quote, urlsplit

from core.application.caller import AccessDenied, current_caller
from core.structured_director import JsonResponse
from slatehand_contracts.errors import error_payload
from slatehand_contracts.http_edge import is_media_upload_path

from .access import load_access_policy
from .agent_timing import AgentTimingLog
from .request_context import current_http_origin, local_browser_session

_MAX_REQUEST_BYTES = 64 * 1024
_MAX_PROJECT_REQUEST_BYTES = 256 * 1024
_MAX_APPLICATION_COMMAND_REQUEST_BYTES = 2 * 1024 * 1024
_MAX_ASSET_REQUEST_BYTES = 32 * 1024 * 1024
_SCENE_SUBTITLE_DOWNLOAD = re.compile(
    r"/api/projects/[0-9a-f]{32}/structured-director/assets/[0-9a-f]{32}/subtitles\.srt"
)
_SCENE_SUBTITLE_TIMEOUT = 660.0
_BODYLESS_DELETE = re.compile(r"/api/projects/[0-9a-f]{32}")
_LOCAL_PATHS = frozenset({"/api/local-connection", "/api/local-session"})
# 这些状态码按 HTTP 规范不得携带响应体与 Content-Length。
_BODYLESS_STATUSES = frozenset({204, 304})


@dataclass(frozen=True, slots=True)
class BinaryResponse:
    status: int
    body: bytes
    media_type: str
    download_name: str | None = None
    cacheable: bool = True


@dataclass(frozen=True, slots=True)
class FileResponse:
    status: int
    body: BinaryIO
    media_type: str
    byte_count: int
    download_name: str | None = None


@dataclass(frozen=True, slots=True)
class CookieResponse:
    status: int
    body: dict[str, Any]
    set_cookie: str


ApiResponse = JsonResponse | BinaryResponse | FileResponse | CookieResponse


class JsonApi(Protocol):
    async def handle(
        self,
        method: str,
        path: str,
        body: bytes = b"",
        *,
        media_type: str | None = None,
    ) -> ApiResponse: ...


class SlatehandHttpServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        api: JsonApi,
        event_loop: asyncio.AbstractEventLoop,
        *,
        access_policy_file: Path | None = None,
        request_timeout_seconds: float = 60.0,
        max_worker_threads: int = 64,
    ) -> None:
        if request_timeout_seconds <= 0:
            raise ValueError("request_timeout_seconds 必须为正数。")
        if max_worker_threads <= 0:
            raise ValueError("max_worker_threads 必须为正数。")
        self.access_policy_file = access_policy_file
        self.local_connection = None
        self.agent_timing: AgentTimingLog | None = None
        self.request_timeout_seconds = request_timeout_seconds
        self._worker_slots = threading.BoundedSemaphore(max_worker_threads)
        if access_policy_file is not None:
            load_access_policy(access_policy_file)
        self.api = api
        self.event_loop = event_loop
        super().__init__(address, SlatehandRequestHandler)

    def process_request(self, request: Any, client_address: Any) -> None:
        self._worker_slots.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._worker_slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._worker_slots.release()

    def _bind_local_api(self) -> None:
        if self.local_connection is None:
            return
        setter = getattr(self.api, "set_local_connection", None)
        if callable(setter):
            setter(self.local_connection)
        port_setter = getattr(self.api, "set_core_port", None)
        if callable(port_setter):
            port_setter(self.server_address[1])

    async def handle_request(
        self,
        method: str,
        path: str,
        body: bytes,
        media_type: str | None,
        authorization: str | None,
        *,
        origin: str | None = None,
        browser_session: bool = False,
    ) -> ApiResponse:
        context = current_http_origin.set(origin)
        browser_context = local_browser_session.set(browser_session)
        try:
            if urlsplit(path).path in _LOCAL_PATHS:
                self._bind_local_api()
                return await self.api.handle(method, path, body, media_type=media_type)
            if self.access_policy_file is None:
                return await self.api.handle(method, path, body, media_type=media_type)
            try:
                policy = load_access_policy(self.access_policy_file)
                caller = policy.authenticate(authorization)
                policy.authorize(caller, method, path, body)
            except AccessDenied as exc:
                return JsonResponse(
                    exc.status,
                    error_payload(
                        exc.code,
                        str(exc),
                        origin="authorization",
                        retry_policy="obtain_authorization_or_user_action",
                    ),
                )
            except (OSError, ValueError):
                return JsonResponse(
                    503,
                    error_payload(
                        "access_policy_unavailable",
                        "访问策略不可用，请求已拒绝。",
                        origin="authorization",
                        retry_policy="restore_access_policy_then_retry",
                    ),
                )
            caller_context = current_caller.set(caller)
            timing = (
                self.agent_timing
                if self.agent_timing is not None
                and caller.role == "agent"
                and AgentTimingLog.applies(urlsplit(path).path)
                else None
            )
            started = time.monotonic()
            try:
                response = await self.api.handle(method, path, body, media_type=media_type)
                if timing is not None:
                    timing.record(
                        caller_id=caller.id,
                        path=urlsplit(path).path,
                        body=body,
                        status=response.status,
                        response_body=response.body,
                        started=started,
                        finished=time.monotonic(),
                    )
                if (
                    self.local_connection
                    and method == "POST"
                    and path == "/api/projects"
                    and response.status == 201
                ):
                    await asyncio.to_thread(self.local_connection.refresh_human_projects)
                return response
            finally:
                current_caller.reset(caller_context)
        finally:
            local_browser_session.reset(browser_context)
            current_http_origin.reset(context)


class SlatehandRequestHandler(BaseHTTPRequestHandler):
    server: SlatehandHttpServer

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET", b"")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch_body("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch_body("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        if _BODYLESS_DELETE.fullmatch(urlsplit(self.path).path):
            self._dispatch("DELETE", b"")
        else:
            self._dispatch_body("DELETE")

    def _dispatch_body(self, method: str) -> None:
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        maximum = _request_body_limit(self.path)
        if maximum != _MAX_ASSET_REQUEST_BYTES and content_type != "application/json":
            self._send_error(415, "unsupported_media_type", "请求必须使用 application/json。")
            return
        try:
            content_length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_error(400, "invalid_content_length", "Content-Length 不合法。")
            return
        if not 0 <= content_length <= maximum:
            message = (
                "媒体文件不能超过 32 MiB。"
                if maximum == _MAX_ASSET_REQUEST_BYTES
                else "请求体过大。"
            )
            self._send_error(413, "request_too_large", message)
            return
        self._dispatch(method, self.rfile.read(content_length), media_type=content_type)

    def _dispatch(self, method: str, body: bytes, *, media_type: str | None = None) -> None:
        connection = self.server.local_connection
        allowed_origins = {"http://127.0.0.1:5173", "http://localhost:5173"}
        authorization = (
            self.headers.get("Authorization")
            if len(self.headers.get_all("Authorization", [])) == 1
            else None
        )
        browser_session = False
        if connection and authorization is None:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
                token = cookie["slatehand_human"].value
                caller = load_access_policy(connection.policy_path).authenticate("Bearer " + token)
                if caller.role == "human":
                    if method != "GET" and self.headers.get("Origin") not in allowed_origins:
                        self._send_error(403, "origin_denied", "请从 Slatehand 页面操作。")
                        return
                    authorization = "Bearer " + token
                    host = self.headers.get("Host", "")
                    browser_session = self.client_address[0] == "127.0.0.1" and bool(
                        re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host)
                    )
            except (KeyError, ValueError, OSError, AccessDenied):
                pass
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.server.handle_request(
                    method,
                    self.path,
                    body,
                    media_type,
                    authorization,
                    origin=self.headers.get("Origin"),
                    browser_session=browser_session,
                ),
                self.server.event_loop,
            )
            timeout = self.server.request_timeout_seconds
            if method == "GET" and _SCENE_SUBTITLE_DOWNLOAD.fullmatch(urlsplit(self.path).path):
                # 历史成片可能要等同步 ASR，而新成片直接读取内嵌轨。
                timeout = max(timeout, _SCENE_SUBTITLE_TIMEOUT)
            response = future.result(timeout=timeout)
        except FutureTimeoutError:
            future.cancel()
            response = JsonResponse(
                504,
                error_payload(
                    "request_timeout",
                    "Slatehand 请求处理超时。",
                    recoverable=True,
                    origin="core_domain",
                    state_changed="unknown",
                    retry_policy="inspect_status_before_retry",
                ),
            )
        except Exception:
            response = JsonResponse(
                500,
                error_payload(
                    "internal_error",
                    "Slatehand 无法完成当前请求。",
                    origin="core_domain",
                    state_changed="unknown",
                    retry_policy="inspect_status_before_retry",
                ),
            )
        if isinstance(response, FileResponse):
            with response.body:
                self._send_binary(response)
        elif isinstance(response, BinaryResponse):
            self._send_binary(response)
        elif isinstance(response, CookieResponse):
            self._send_cookie_json(response)
        else:
            self._send_json(response.status, response.body)

    def _send_binary(self, response: BinaryResponse | FileResponse) -> None:
        total = response.byte_count if isinstance(response, FileResponse) else len(response.body)
        start, end = 0, total - 1
        status = response.status
        content_range: str | None = None
        requested_range = self.headers.get("Range") if response.status == 200 else None
        if requested_range is not None:
            try:
                start, end = _parse_byte_range(requested_range, total)
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
            content_range = f"bytes {start}-{end}/{total}"
        self.send_response(status)
        self.send_header("Content-Type", response.media_type)
        self.send_header("Content-Length", str(end - start + 1))
        cacheable = response.download_name is None and (
            isinstance(response, FileResponse) or response.cacheable
        )
        if cacheable:
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")
        else:
            self.send_header("Cache-Control", "private, no-store")
        if response.download_name is not None:
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(response.download_name, safe='')}",
            )
        self.send_header("Accept-Ranges", "bytes")
        if content_range is not None:
            self.send_header("Content-Range", content_range)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if isinstance(response, FileResponse):
            response.body.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = response.body.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                if not self._write_body(chunk):
                    break
                remaining -= len(chunk)
        else:
            self._write_body(memoryview(response.body)[start : end + 1])

    def _send_error(self, status: int, code: str, message: str) -> None:
        authorization = code in {"origin_denied", "login_expired"}
        self._send_json(
            status,
            error_payload(
                code,
                message,
                recoverable=not authorization,
                origin="authorization" if authorization else "core_parser",
                retry_policy=(
                    "obtain_authorization_or_user_action"
                    if authorization
                    else "fix_arguments_and_retry"
                ),
            ),
        )

    def _send_json(self, status: int, value: dict[str, Any]) -> None:
        bodyless = status in _BODYLESS_STATUSES
        body = b""
        compressed = False
        if not bodyless:
            body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            compressed = len(body) >= 1_024 and _accepts_gzip(
                self.headers.get("Accept-Encoding", "")
            )
            if compressed:
                body = gzip.compress(body, compresslevel=5)
        self.send_response(status)
        if not bodyless:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if not bodyless:
            self.send_header("Vary", "Accept-Encoding")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self._write_body(body)

    def _send_cookie_json(self, response: CookieResponse) -> None:
        bodyless = response.status in _BODYLESS_STATUSES
        if bodyless:
            body = b""
        else:
            body = json.dumps(response.body, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        self.send_response(response.status)
        if not bodyless:
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Set-Cookie", response.set_cookie)
        self.end_headers()
        self._write_body(body)

    def _write_body(self, body: bytes | memoryview) -> bool:
        """写响应体；客户端提前断开不是服务端错误，静默收尾并关闭连接。"""
        if not body:
            return True
        try:
            self.wfile.write(body)
            return True
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            return False

    def log_message(self, format: str, *args: object) -> None:
        super().log_message(format, *args)


def _request_body_limit(path: str) -> int:
    route_path = urlsplit(path).path
    if is_media_upload_path(route_path):
        return _MAX_ASSET_REQUEST_BYTES
    if route_path == "/api/projects":
        return _MAX_PROJECT_REQUEST_BYTES
    if re.fullmatch(
        r"/api/projects/[0-9a-f]{32}/structured-director/director-plan",
        route_path,
    ):
        return _MAX_PROJECT_REQUEST_BYTES
    # 人工保存脚本提交整份 Scene 列表，与结构化命令同属大请求。
    if re.fullmatch(
        r"/api/projects/[0-9a-f]{32}/structured-director/"
        r"(?:application/commands|director-script)",
        route_path,
    ):
        return _MAX_APPLICATION_COMMAND_REQUEST_BYTES
    return _MAX_REQUEST_BYTES


def _accepts_gzip(value: str) -> bool:
    for item in value.lower().split(","):
        coding, *parameters = (part.strip() for part in item.split(";"))
        if coding not in {"gzip", "*"}:
            continue
        if any(parameter.replace(" ", "") == "q=0" for parameter in parameters):
            continue
        return True
    return False


def _parse_byte_range(value: str, total_bytes: int) -> tuple[int, int]:
    if total_bytes <= 0 or not value.startswith("bytes=") or "," in value:
        raise ValueError("Range 不合法。")
    start_text, separator, end_text = value[6:].strip().partition("-")
    if not separator:
        raise ValueError("Range 不合法。")
    if not start_text:
        suffix_length = int(end_text)
        if suffix_length <= 0:
            raise ValueError("Range 不合法。")
        return max(0, total_bytes - suffix_length), total_bytes - 1
    start = int(start_text)
    if start < 0 or start >= total_bytes:
        raise ValueError("Range 超出资源范围。")
    end = total_bytes - 1 if not end_text else min(int(end_text), total_bytes - 1)
    if end < start:
        raise ValueError("Range 不合法。")
    return start, end
