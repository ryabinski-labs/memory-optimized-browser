"""MCP client adapter: JSON-RPC tools/call over the loopback HTTP endpoint."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .ports import McpResponse

_UNSET = object()


class McpClientAdapter:
    def __init__(self, endpoint: str, token: str, *, timeout: float = 90.0) -> None:
        self.endpoint = endpoint
        self.token = token
        self.timeout = timeout
        self._next_id = 0

    def call(self, tool: str, args: dict | None = None, token: object = _UNSET) -> McpResponse:
        """Call a tool. `token=None` explicitly sends no Authorization header;
        omitting the argument uses the client's configured token."""
        bearer = self.token if token is _UNSET else token
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        self._next_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": args or {}},
        }
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                status = int(response.status)
                body = json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            body = json.loads(exc.read() or b"{}")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if status == 200 and isinstance(body, dict) and "result" in body:
            return McpResponse(status=status, body=body["result"], elapsed_ms=elapsed_ms)
        return McpResponse(status=status, body=body, elapsed_ms=elapsed_ms)
