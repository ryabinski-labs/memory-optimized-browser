"""MCP server contract: JSON-RPC 2.0 tools over Streamable HTTP on 127.0.0.1.

Reference implementation of the PRD §6 surface for this repo. The shipped
fork embeds the same policy in the browser; here it runs as a loopback-only
Python server driving the browser engine. Security posture: bearer token,
401 on missing/invalid, 60 req/s per client, secret-blind responses,
http/https only for navigation and script evaluation, incognito hidden
unless the human enables the panel toggle, audits without payloads.
"""

from __future__ import annotations

import http.client
import hmac
import json
import os
import ssl
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import mcp
from .cdp import CDPError

TOOL_SCHEMAS: dict[str, dict] = {
    "tabs_list": {},
    "tabs_open": {"url": "string", "incognito": "boolean?"},
    "tabs_close": {"tab_id": "string"},
    "tabs_select": {"tab_id": "string"},
    "navigate": {"url": "string", "tab_id": "string?"},
    "click": {"selector": "string", "tab_id": "string?"},
    "type": {"selector": "string", "text": "string", "tab_id": "string?"},
    "scroll": {"dy": "integer", "tab_id": "string?"},
    "screenshot": {"tab_id": "string?"},
    "snapshot": {"tab_id": "string?"},
    "evaluate_script": {"script": "string", "tab_id": "string?", "url": "string?"},
    "wait_for": {"selector": "string", "tab_id": "string?"},
    "downloads_list": {},
    "download": {"url": "string", "filename": "string?"},
    "bookmarks_list": {},
    "bookmarks_create": {"name": "string", "url": "string"},
    "bookmarks_update": {"id": "string", "name": "string?", "url": "string?"},
    "bookmarks_delete": {"id": "string"},
    "history_search": {"query": "string"},
    "cookies_metadata": {},
    "autofill_password": {"url": "string"},
    "memory_stats": {},
    "memory_freeze": {"tab_id": "string"},
    "memory_discard": {"tab_id": "string"},
}


class ToolError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class McpServer:
    def __init__(
        self,
        engine,
        *,
        url_mapper=None,
        insecure_tls: bool = False,
    ) -> None:
        self.engine = engine
        self.url_mapper = url_mapper
        self.insecure_tls = insecure_tls
        self.token = mcp.generate_token()
        self.incognito_toggle = False
        self.counters = {"auth_failures": 0, "denied_schemes": 0, "denied_incognito": 0}
        self.limiter = mcp.RateLimiter()
        self.download_dir = Path(engine.download_dir)
        self.audit_dir = Path(engine.work_dir) / "audit"

        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                owner._handle(self)

            def do_GET(self) -> None:  # noqa: N802
                self.send_response(405)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.httpd.server_address[1])
        self.thread = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "McpServer":
        import threading

        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def close(self) -> None:
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()

    def endpoint_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def set_token(self, token: str) -> None:
        self.token = token

    def set_incognito_toggle(self, on: bool) -> None:
        self.incognito_toggle = bool(on)

    def set_download_dir(self, path: Path) -> None:
        self.download_dir = Path(path)

    def counters_snapshot(self) -> dict:
        return dict(self.counters)

    # -- HTTP --------------------------------------------------------------
    def _handle(self, handler: BaseHTTPRequestHandler) -> None:
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
            status, body = self._dispatch(handler.headers.get("Authorization", ""), payload)
        except json.JSONDecodeError:
            status, body = 400, {"error": {"code": -32700, "message": "invalid JSON"}}
        encoded = json.dumps(body).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(encoded)))
        handler.end_headers()
        handler.wfile.write(encoded)

    def _audit(self, tool: str, status: int, started: float) -> None:
        mcp.append_audit(
            self.audit_dir,
            {
                "tool": tool,
                "status": status,
                "duration_ms": round((time.perf_counter() - started) * 1000.0, 3),
                "client_id": "mcp",
            },
        )

    def _dispatch(self, authorization: str, payload: dict) -> tuple[int, dict]:
        request_id = payload.get("id")
        token = ""
        if authorization.startswith("Bearer "):
            token = authorization[len("Bearer "):].strip()
        if not hmac.compare_digest(token, self.token):
            self.counters["auth_failures"] += 1
            self._audit("auth", 401, time.perf_counter())
            return 401, {"jsonrpc": "2.0", "id": request_id,
                          "error": {"code": -32001, "message": "unauthorized"}}
        if not self.limiter.allow(time.monotonic()):
            return 429, {"jsonrpc": "2.0", "id": request_id,
                          "error": {"code": -32002, "message": "rate limit exceeded"}}
        method = payload.get("method")
        if method == "initialize":
            return 200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "memory-browser", "version": "0.1.0"},
                },
            }
        if method == "tools/list":
            return 200, {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "tools": [
                        {
                            "name": name,
                            "description": name.replace("_", " "),
                            "inputSchema": {"type": "object", "properties": schema},
                        }
                        for name, schema in TOOL_SCHEMAS.items()
                    ]
                },
            }
        if method != "tools/call":
            return 404, {"jsonrpc": "2.0", "id": request_id,
                          "error": {"code": -32601, "message": "method not found"}}
        params = payload.get("params") or {}
        tool = str(params.get("name", ""))
        arguments = params.get("arguments") or {}
        if tool not in TOOL_SCHEMAS:
            return 404, {"jsonrpc": "2.0", "id": request_id,
                          "error": {"code": -32601, "message": f"unknown tool: {tool}"}}
        started = time.perf_counter()
        try:
            structured = self._call_tool(tool, arguments)
        except ToolError as exc:
            self._audit(tool, exc.status, started)
            return exc.status, {"jsonrpc": "2.0", "id": request_id,
                                 "error": {"code": -32000, "message": exc.message}}
        except CDPError as exc:
            self._audit(tool, 500, started)
            return 500, {"jsonrpc": "2.0", "id": request_id,
                          "error": {"code": -32000, "message": str(exc)}}
        self._audit(tool, 200, started)
        return 200, {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(structured)}],
                "structuredContent": structured,
                "isError": False,
            },
        }

    # -- policy helpers ----------------------------------------------------
    def _deny_scheme(self, url: str) -> None:
        if mcp.classify_scheme(url) != "allow":
            self.counters["denied_schemes"] += 1
            raise ToolError(403, "scheme not allowed: only http and https")

    def _tab(self, arguments: dict, *, require_id: bool = False):
        tab_id = str(arguments.get("tab_id") or "")
        if not tab_id and not require_id:
            tab_id = str(self.engine.active_tab or "")
        tab = self.engine.tabs.get(tab_id)
        if tab is None and not require_id and not tab_id:
            created = self.engine.open_tab("about:blank")
            tab = self.engine.tabs.get(created)
        if tab is None:
            raise ToolError(404, "tab not found")
        if tab.incognito and not self.incognito_toggle:
            self.counters["denied_incognito"] += 1
            raise ToolError(403, "incognito access requires the human panel toggle")
        return tab

    # -- tools -------------------------------------------------------------
    def _call_tool(self, tool: str, args: dict) -> dict:
        if tool == "tabs_list":
            self.engine.ensure_launched()
            tabs = [
                {"id": tab.id, "url": tab.url, "title": tab.url, "incognito": tab.incognito}
                for tab in self.engine.tabs.values()
                if self.incognito_toggle or not tab.incognito
            ]
            return {"tabs": tabs}
        if tool == "tabs_open":
            url = str(args.get("url") or "")
            if not url:
                raise ToolError(400, "url is required")
            self._deny_scheme(url)
            incognito = bool(args.get("incognito"))
            if incognito and not self.incognito_toggle:
                self.counters["denied_incognito"] += 1
                raise ToolError(403, "incognito access requires the human panel toggle")
            if incognito:
                tab_id = self.engine.open_incognito()
                self.engine.navigate(tab_id, url)
            else:
                tab_id = self.engine.open_tab(url)
            return {"tab_id": tab_id}
        if tool == "tabs_close":
            tab = self._tab(args, require_id=True)
            self.engine.close_tab(tab.id)
            return {"closed": tab.id}
        if tool == "tabs_select":
            tab = self._tab(args, require_id=True)
            self.engine.activate(tab.id)
            return {"selected": tab.id}
        if tool == "navigate":
            url = str(args.get("url") or "")
            if not url:
                raise ToolError(400, "url is required")
            self._deny_scheme(url)
            tab = self._tab(args)
            result = self.engine.navigate(tab.id, url)
            if not result:
                raise ToolError(502, "navigation failed")
            return {"url": result}
        if tool == "click":
            selector = str(args.get("selector") or "")
            tab = self._tab(args)
            self.engine.click(selector, tab.id)
            return {"clicked": selector}
        if tool == "type":
            selector = str(args.get("selector") or "")
            text = str(args.get("text") or "")
            tab = self._tab(args)
            self.engine.type_text(selector, text, tab.id)
            return {"typed": selector}
        if tool == "scroll":
            dy = int(args.get("dy") or 0)
            tab = self._tab(args)
            self.engine.scroll(dy, tab.id)
            return {"scrolled": dy}
        if tool == "screenshot":
            tab = self._tab(args)
            image = self.engine.screenshot(tab.id)
            if not image:
                raise ToolError(502, "screenshot failed")
            return {"image_base64": image}
        if tool == "snapshot":
            tab = self._tab(args)
            value = self.engine.evaluate("document.body.innerText", tab.id)
            return {"value": value}
        if tool == "evaluate_script":
            script = str(args.get("script") or "")
            url = args.get("url")
            if url:
                self._deny_scheme(str(url))
            tab = self._tab(args)
            started = time.monotonic()
            try:
                value = self.engine.evaluate(script, tab.id, timeout_ms=30000)
            except CDPError as exc:
                elapsed = time.monotonic() - started
                message = exc.message.lower()
                timed_out = elapsed >= 29.0 or any(
                    marker in message for marker in ("terminated", "timeout", "internal error")
                )
                if timed_out:
                    raise ToolError(504, "script exceeded the 30 second limit") from None
                raise
            return {"value": value}
        if tool == "wait_for":
            selector = str(args.get("selector") or "")
            tab = self._tab(args)
            return {"found": self.engine.wait_for(selector, tab.id)}
        if tool == "downloads_list":
            self.engine.ensure_launched()
            files = [
                str(path.name)
                for path in sorted(self.download_dir.glob("*"))
                if path.is_file()
            ]
            return {"files": files}
        if tool == "download":
            return self._download(args)
        if tool == "bookmarks_list":
            self.engine.ensure_launched()
            return {"bookmarks": [dict(entry) for entry in self.engine.bookmarks_store]}
        if tool == "bookmarks_create":
            self.engine.ensure_launched()
            name = str(args.get("name") or "")
            url = str(args.get("url") or "")
            if not name or not url:
                raise ToolError(400, "name and url are required")
            bookmark = {"id": uuid.uuid4().hex, "name": name, "url": url, "folder": "Bookmarks bar"}
            self.engine.bookmarks_store.append(bookmark)
            if self.engine.profile_dir:
                self.engine._persist_bookmarks(self.engine.profile_dir)
            return {"id": bookmark["id"]}
        if tool == "bookmarks_update":
            self.engine.ensure_launched()
            bookmark_id = str(args.get("id") or "")
            bookmark = next(
                (entry for entry in self.engine.bookmarks_store if entry["id"] == bookmark_id),
                None,
            )
            if bookmark is None:
                raise ToolError(404, "bookmark not found")
            if args.get("name") is not None:
                bookmark["name"] = str(args["name"])
            if args.get("url") is not None:
                bookmark["url"] = str(args["url"])
            if self.engine.profile_dir:
                self.engine._persist_bookmarks(self.engine.profile_dir)
            return {"updated": bookmark_id}
        if tool == "bookmarks_delete":
            self.engine.ensure_launched()
            bookmark_id = str(args.get("id") or "")
            before = len(self.engine.bookmarks_store)
            self.engine.bookmarks_store[:] = [
                entry for entry in self.engine.bookmarks_store if entry["id"] != bookmark_id
            ]
            if len(self.engine.bookmarks_store) == before:
                raise ToolError(404, "bookmark not found")
            if self.engine.profile_dir:
                self.engine._persist_bookmarks(self.engine.profile_dir)
            return {"deleted": bookmark_id}
        if tool == "history_search":
            self.engine.ensure_launched()
            query = str(args.get("query") or "").lower()
            rows = [
                row
                for row in self.engine.history()
                if not query
                or query in str(row.get("url", "")).lower()
                or query in str(row.get("title", "")).lower()
            ]
            return {"rows": rows}
        if tool == "cookies_metadata":
            self.engine.ensure_launched()
            entries = [
                {
                    "name": cookie["name"],
                    "domain": cookie["host"],
                    "path": cookie["path"],
                    "expiry": 0,
                    "size": len(cookie["name"]) + len(cookie["value"]),
                    "secure": cookie["secure"],
                    "httpOnly": cookie["httponly"],
                }
                for cookie in self.engine.cookies
            ]
            return {"cookies": entries}
        if tool == "autofill_password":
            url = str(args.get("url") or "")
            if not url:
                raise ToolError(400, "url is required")
            fields = self.engine.autofill(url)
            return {"filled": fields > 0, "fields": fields}
        if tool == "memory_stats":
            return self.engine.memory_stats()
        if tool == "memory_freeze":
            tab = self._tab(args, require_id=True)
            self.engine.hide_tab(tab.id, 300)
            return {"frozen": tab.id}
        if tool == "memory_discard":
            tab = self._tab(args, require_id=True)
            self.engine.discard(tab.id)
            return {"discarded": tab.id}
        raise ToolError(404, f"unknown tool: {tool}")

    # -- download ----------------------------------------------------------
    def _download(self, args: dict) -> dict:
        url = str(args.get("url") or "")
        if not url:
            raise ToolError(400, "url is required")
        self._deny_scheme(url)
        if not mcp.is_public_download_url(url):
            raise ToolError(400, "download URL must be a public http(s) host")
        filename = str(args.get("filename") or Path(urllib.parse.urlsplit(url).path).name)
        if not mcp.check_download_path(filename, self.download_dir):
            raise ToolError(400, "download path escapes the default directory")
        payload = self._fetch(url)
        if not mcp.check_download_size(len(payload)):
            raise ToolError(400, "download exceeds 500 MB")
        self.download_dir.mkdir(parents=True, exist_ok=True)
        destination = (self.download_dir / filename).resolve()
        import tempfile

        handle = tempfile.NamedTemporaryFile(
            dir=self.download_dir, prefix=".download-", delete=False
        )
        try:
            with handle:
                handle.write(payload)
            os.replace(handle.name, destination)
        finally:
            if os.path.exists(handle.name):
                os.unlink(handle.name)
        return {"path": str(destination), "size": len(payload)}

    def _fetch(self, url: str) -> bytes:
        parsed = urllib.parse.urlsplit(url)
        mapped = self.url_mapper(parsed.hostname) if self.url_mapper else None
        host = mapped[0] if mapped else parsed.hostname
        port = mapped[1] if mapped else (parsed.port or (443 if parsed.scheme == "https" else 80))
        if parsed.scheme == "https":
            context = (
                ssl._create_unverified_context()
                if self.insecure_tls
                else ssl.create_default_context()
            )
            connection = http.client.HTTPSConnection(host, port, context=context, timeout=30)
        else:
            connection = http.client.HTTPConnection(host, port, timeout=30)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        try:
            connection.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", parsed.netloc)
            connection.putheader("Connection", "close")
            connection.endheaders()
            response = connection.getresponse()
            if response.status != 200:
                raise ToolError(400, f"download failed with HTTP {response.status}")
            length = response.getheader("Content-Length")
            if length and int(length) > mcp.DOWNLOAD_LIMIT_BYTES:
                raise ToolError(400, "download exceeds 500 MB")
            chunks = []
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > mcp.DOWNLOAD_LIMIT_BYTES:
                    raise ToolError(400, "download exceeds 500 MB")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            connection.close()
