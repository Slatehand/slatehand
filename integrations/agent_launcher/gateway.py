"""隔离网络出口：固定 Core 路由与公共 HTTPS 隧道，不接管模型鉴权。"""

import base64
import hmac
import http.client
import ipaddress
import json
import os
import re
import select
import socket
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from slatehand_contracts.footage import SCHEMAS as FOOTAGE_SCHEMAS

# 这些固定的厂商服务域名由厂商控制，不接受 Agent 自定义链式代理目标。
# 标准 CONNECT 会由宿主代理重新解析域名，只有这些目标委托给受信宿主代理。
HOST_PROXY_TARGETS = frozenset(
    {
        "aicode.googleapis.com",
        "cloudcode-pa.googleapis.com",
        "daily-cloudcode-pa.googleapis.com",
        "autopush-cloudcode-pa.sandbox.googleapis.com",
        "preprod-daily-cloudcode-pa.sandbox.googleapis.com",
        "generativelanguage.googleapis.com",
        "aiplatform.googleapis.com",
        "s-aiplatform.googleapis.com",
        "jetski-webchannel.googleapis.com",
        "oauth2.googleapis.com",
        "oauth2.mtls.googleapis.com",
        "play.googleapis.com",
        "chatgpt.com",
        "auth.openai.com",
        "api.openai.com",
        "api.anthropic.com",
        "claude.ai",
        "claude.com",
        "platform.claude.com",
        "sso.claude.com",
    }
)
_SOL_SOCKET = socket.SOL_SOCKET
_SO_KEEPALIVE = socket.SO_KEEPALIVE


def _host_proxy_port():
    proxy_port = os.environ.get("SLATEHAND_HOST_PROXY_PORT")
    if not proxy_port:
        return None
    port = int(proxy_port)
    if not 1 <= port <= 65535:
        raise ValueError("宿主代理端口不合法")
    return port


def _query_doh_a_records(host, *, proxy_port=None):
    if proxy_port is None:
        connection = http.client.HTTPSConnection("1.1.1.1", timeout=10)
    else:
        connection = http.client.HTTPSConnection("host.docker.internal", proxy_port, timeout=10)
        connection.set_tunnel("1.1.1.1", 443)
    try:
        connection.request(
            "GET", f"/dns-query?name={host}&type=A", headers={"Accept": "application/dns-json"}
        )
        response = connection.getresponse()
        body = response.read(65537)
        if response.status != 200 or len(body) > 65536:
            raise ValueError("公网解析失败")
        answer = json.loads(body)
        if not isinstance(answer, dict) or answer.get("Status") != 0:
            raise ValueError("公网解析失败")
        ips = [ipaddress.IPv4Address(a["data"]) for a in answer.get("Answer", []) if a["type"] == 1]
        if not ips or any(not ip.is_global for ip in ips):
            raise ValueError("解析结果不是公网目标")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (str(ip), 443)) for ip in ips]
    finally:
        connection.close()


def public_addresses(host):
    """仅连接校验后的公网 IP；本机 DNS 被代理替换时通过固定 TLS 出口重新解析。"""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not literal.is_global:
        raise ValueError("私网目标不可访问")
    if not re.fullmatch(r"[a-zA-Z0-9.-]+", host) or "." not in host:
        raise ValueError("目标域名不合法")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if addresses and all(ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        return addresses
    # 固定公网 IP + 标准 TLS 证书校验，避免系统 DNS 的 Fake-IP 再次介入。
    try:
        return _query_doh_a_records(host)
    except (OSError, http.client.HTTPException):
        proxy_port = _host_proxy_port()
        if proxy_port is None:
            raise
        return _query_doh_a_records(host, proxy_port=proxy_port)


@contextmanager
def model_upstream(host, addresses):
    """固定厂商服务保留域名经宿主代理分流；其它目标始终连接已校验 IP。"""
    port = _host_proxy_port()
    if port is not None and host.lower().rstrip(".") in HOST_PROXY_TARGETS:
        proxy = http.client.HTTPConnection("host.docker.internal", port, timeout=30)
        try:
            proxy.set_tunnel(host, 443)
            proxy.connect()
            yield proxy.sock
        finally:
            proxy.close()
        return
    with socket.socket(addresses[0][0], socket.SOCK_STREAM) as upstream:
        upstream.settimeout(30)
        upstream.connect(addresses[0][4])
        yield upstream


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):  # noqa: N802
        self.forward()

    def do_POST(self):  # noqa: N802
        self.forward()

    def do_CONNECT(self):  # noqa: N802
        expected = (
            "Basic " + base64.b64encode(("pi:" + os.environ["GATEWAY_TOKEN"]).encode()).decode()
        )
        if not hmac.compare_digest(self.headers.get("Proxy-Authorization", ""), expected):
            return self.reject(403)
        tunnel_open = False
        try:
            host, port = self.path.rsplit(":", 1)
            if port != "443" or not host or any(c in host for c in "/@?#[]"):
                return self.reject(403)
            try:
                addresses = public_addresses(host)
            except (ValueError, OSError, KeyError, TypeError, http.client.HTTPException):
                return self.reject(403)
            with model_upstream(host, addresses) as upstream:
                self.send_response(200)
                self.end_headers()
                tunnel_open = True
                self.close_connection = True
                peers = (self.connection, upstream)
                for peer in peers:
                    with suppress(AttributeError, OSError):
                        peer.setsockopt(_SOL_SOCKET, _SO_KEEPALIVE, 1)
                while ready := select.select(peers, [], [], 300)[0]:
                    for source in ready:
                        content = source.recv(65536)
                        if not content:
                            return
                        (upstream if source is self.connection else self.connection).sendall(
                            content
                        )
        except (OSError, ValueError, http.client.HTTPException):
            # 指定宿主代理失败时拒绝，不回退到另一个出口；错误正文不含凭据。
            if not tunnel_open:
                self.reject(502)
            self.close_connection = True

    def core_target(self):
        # http.server canonicalizes a leading "//" before dispatch. Match the raw target as well.
        parts = self.requestline.split()
        if len(parts) < 2 or parts[1] != self.path:
            return None
        method = self.command
        path = self.path
        if os.environ.get("SLATEHAND_SCOPE") == "playground":
            if (method == "POST" and path == "/api/playground/commands") or (
                method == "GET"
                and re.fullmatch(r"/api/playground/assets/[0-9a-f]{32}/content", path)
            ):
                return path, 30
            return None

        project_id = os.environ.get("PROJECT_ID", "")
        if not re.fullmatch(r"[0-9a-f]{32}", project_id):
            return None
        prefix = f"/api/projects/{project_id}/structured-director"
        if method == "GET" and re.fullmatch(
            re.escape(prefix) + r"/assets/[0-9a-f]{32}/content", path
        ):
            return path, 30
        if method != "POST":
            return None
        if path == prefix + "/application/commands":
            return path, 30
        footage = prefix + "/footage/"
        if path == "/api/footage/access":
            return footage + "footage_access", 5
        if path.startswith(footage):
            operation = path.removeprefix(footage)
            if operation in FOOTAGE_SCHEMAS:
                timeout = {"search_footage": 65, "inspect_footage": 35, "footage_access": 5}
                return path, timeout.get(operation, 30)
        return None

    def forward(self):
        target = self.core_target()
        if target is None:
            return self.reject(403)
        path, timeout = target
        try:
            # 请求体大小只由 Core 按路由裁决（超限返回结构化 413）；网关按块转发，不整体缓存。
            size = int(self.headers.get("Content-Length", "0"))
            if size < 0:
                return self.reject(400)
            connection = http.client.HTTPConnection(
                "host.docker.internal", int(os.environ["CORE_PORT"]), timeout=timeout
            )
            headers = {
                "Authorization": self.headers.get("Authorization", ""),
                "Content-Type": "application/json",
                "Content-Length": str(size),
            }
            try:
                connection.request(self.command, path, body=self.body_chunks(size), headers=headers)
                response = connection.getresponse()
                self.send_response(response.status)
                self.send_header(
                    "Content-Type", response.getheader("Content-Type", "application/json")
                )
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            finally:
                connection.close()
        except (OSError, ValueError, http.client.HTTPException):
            # 不重试、不打印请求/凭据。
            self.close_connection = True

    def body_chunks(self, size):
        remaining = size
        while remaining:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                raise ConnectionError("请求体提前结束")
            remaining -= len(chunk)
            yield chunk

    def reject(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Gateway).serve_forever()
