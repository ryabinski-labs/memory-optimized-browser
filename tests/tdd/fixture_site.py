"""Isolated TLS fixture site for the browser and MCP adapter tests.

Binds 127.0.0.1 only. Chrome reaches the synthetic hosts through
--host-resolver-rules and accepts the generated certificate only because
the session passes --ignore-certificate-errors (test arrangement only).
All content is synthetic; no real site or user data is involved.
"""

from __future__ import annotations

import datetime
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOSTS = [
    "fixture.test",
    "www.fixture.test",
    "news.fixture.test",
    "docs.fixture.test",
    "later.fixture.test",
    "login.fixture.test",
    "a.fixture.test",
    "b.fixture.test",
    "c.fixture.test",
    "crud.fixture.test",
    "fixture-session.test",
]

FILE_BYTES = b"fixture-download-payload\n" * 4096

PAGES = {
    "/login": b"""<!doctype html><html><body>
<h1>Fixture Login</h1>
<form><input id="username" type="text"><input id="password" type="password"><button id="submit" type="button">Sign in</button></form>
</body></html>""",
    "/incognito-check": b"""<!doctype html><html><body>
<div id="marker"></div>
<button id="incognito-login" type="button">Log in</button>
<script>
document.getElementById('incognito-login').addEventListener('click', function () {
  document.cookie = 'fixture_incognito_cookie=1; path=/; SameSite=Lax';
  document.getElementById('marker').innerText = 'fixture-logged-in';
});
</script>
</body></html>""",
    "/mcp-page": b"""<!doctype html><html><body>
<button id="fixture-btn" type="button">Click me</button>
<div id="effect"></div>
<script>
document.getElementById('fixture-btn').addEventListener('click', function () {
  document.getElementById('effect').innerText = 'fixture-click-effect';
  document.body.dataset.clicked = 'fixture-click-effect';
});
</script>
</body></html>""",
    "/beforeunload": b"""<!doctype html><html><body>
<form><input id="unsaved" type="text" value="dirty"></form>
<script>
window.onbeforeunload = function (event) { event.preventDefault(); event.returnValue = 'unsaved changes'; return 'unsaved changes'; };
</script>
</body></html>""",
}


def _make_certificate(directory: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture.test")])
    san = x509.SubjectAlternativeName(
        [x509.DNSName(host) for host in HOSTS] + [x509.DNSName("*.fixture.test")]
    )
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(san, critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / "fixture-cert.pem"
    key_path = directory / "fixture-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, body: bytes, content_type: str = "text/html") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        host = (self.headers.get("Host") or "fixture.test").split(":", 1)[0]
        if path == "/file.bin":
            self._send(200, FILE_BYTES, "application/octet-stream")
            return
        if host == "login.fixture.test" and path in ("/", "/login"):
            self._send(200, PAGES["/login"])
            return
        if host == "fixture.test" and path in ("/", "/mcp-page"):
            self._send(200, PAGES["/mcp-page"])
            return
        if path == "/session-check":
            cookie = self.headers.get("Cookie", "")
            marker = "fixture-logged-in" if "fixture_session=fixture-cookie-secret" in cookie else "logged-out"
            body = (
                "<!doctype html><html><body><div id='marker'>"
                f"{marker}"
                "</div><div id='session'>session</div></body></html>"
            ).encode()
            self._send(200, body)
            return
        if path in PAGES:
            self._send(200, PAGES[path])
            return
        body = (
            f"<!doctype html><html><head><title>{host}</title></head><body>"
            f"<h1>{host}</h1><div id='page'>{path}</div></body></html>"
        ).encode()
        self._send(200, body)

    def log_message(self, *args) -> None:  # silence per-request logging
        pass


class FixtureSite:
    def __init__(self) -> None:
        self.work_dir = Path(tempfile.mkdtemp(prefix="mb-fixture-site-"))
        cert_path, key_path = _make_certificate(self.work_dir)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert_path, key_path)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = int(self.server.server_address[1])
        self.thread: threading.Thread | None = None

    def start(self) -> "FixtureSite":
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def host_rules(self) -> str:
        return ", ".join(f"MAP {host} 127.0.0.1:{self.port}" for host in HOSTS)

    def chrome_args(self) -> list[str]:
        return [
            "--ignore-certificate-errors",
            f"--host-resolver-rules={self.host_rules}",
        ]

    def map_url(self, host: str | None) -> tuple[str, int] | None:
        """Map a fixture hostname to the loopback TLS server (downloads)."""
        if not host:
            return None
        for known in HOSTS:
            if host == known or host.endswith("." + known):
                return ("127.0.0.1", self.port)
        return None

    def close(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()


_started: FixtureSite | None = None


def start() -> FixtureSite:
    global _started
    if _started is None:
        _started = FixtureSite().start()
    return _started
