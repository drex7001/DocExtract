"""A SAML identity provider for the Playwright tests (frontend/e2e/sso.spec.ts), on its own origin so the response
reaches DocExtract as a real cross-site POST.

- `GET /metadata` — its metadata (entity id, HTTP-Redirect sign-in URL, signing certificate);
- `GET /sso?SAMLRequest=…` — a sign-in page: an email field and "Sign in";
- `POST /sso` — signs an assertion for that email in answer to the request and auto-posts it to the ACS URL;
- `GET /healthz`.

Test harness only (signs whatever email is typed). Port: E2E_IDP_PORT (default 8769).
"""

from __future__ import annotations

import base64
import html
import os
import re
import sys
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from tests.samlutil import SamlIdP  # noqa: E402

PORT = int(os.environ.get("E2E_IDP_PORT", "8769"))
BASE = f"http://127.0.0.1:{PORT}"
IDP = SamlIdP(entity_id=f"{BASE}/metadata", sso_url=f"{BASE}/sso")


def _request(saml_request: str) -> dict[str, str]:
    xml = zlib.decompress(base64.b64decode(saml_request), -15).decode()
    found = {
        "id": re.search(r'\sID="([^"]+)"', xml),
        "acs": re.search(r'AssertionConsumerServiceURL="([^"]+)"', xml),
        "issuer": re.search(r"<saml:Issuer>([^<]+)</saml:Issuer>", xml),
    }
    return {key: html.unescape(match.group(1)) for key, match in found.items() if match}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: str, content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - http.server's naming
        url = urlsplit(self.path)
        if url.path == "/healthz":
            self._send(200, "ok", "text/plain")
        elif url.path == "/metadata":
            self._send(200, IDP.metadata(), "application/samlmetadata+xml")
        elif url.path == "/sso":
            saml_request = parse_qs(url.query).get("SAMLRequest", [""])[0]
            self._send(
                200,
                "<!doctype html><title>Test IdP</title><h1>Test identity provider</h1>"
                '<form method="post" action="/sso">'
                f'<input type="hidden" name="SAMLRequest" value="{html.escape(saml_request)}">'
                '<label>Email <input name="email" type="email"></label> <button type="submit">Sign in</button>'
                "</form>",
            )
        else:
            self._send(404, "not found", "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        form = parse_qs(self.rfile.read(length).decode())
        request = _request(form["SAMLRequest"][0])
        response = IDP.response(
            email=form["email"][0],
            audience=request["issuer"],
            acs_url=request["acs"],
            in_response_to=request["id"],
        )
        self._send(
            200,
            '<!doctype html><title>Signing in…</title><body onload="document.forms[0].submit()">'
            f'<form method="post" action="{html.escape(request["acs"])}">'
            f'<input type="hidden" name="SAMLResponse" value="{html.escape(response)}">'
            "<noscript><button>Continue</button></noscript></form></body>",
        )

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
