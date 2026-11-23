#!/usr/bin/env python3
"""EC2 のインスタンス情報の窓口 (IMDS) の代用品。テスト用です。

169.254.169.254 の 80 番で待ち受けます。
- 起動時の情報は /etc/fake-imds/user-data から読みます。
- インスタンスの識別子とセッションの名前は、/run/fake-imds/ のファイルから読みます。
- 認証情報は、決まった仮の値を返します。
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROLE = "test-role"
CREDENTIALS = {
    "Code": "Success",
    "LastUpdated": "2026-01-01T00:00:00Z",
    "Type": "AWS-HMAC",
    "AccessKeyId": "testing",
    "SecretAccessKey": "testing",
    "Token": "testing",
    "Expiration": "2099-01-01T00:00:00Z",
}


def read(path: str, default: str = "") -> str:
    file = Path(path)
    return file.read_text() if file.exists() else default


def lookup(path: str) -> str | None:
    if path == "/latest/user-data":
        return read("/etc/fake-imds/user-data")
    if path == "/latest/meta-data/instance-id":
        return read("/run/fake-imds/instance-id", "i-00000000000000000")
    if path == "/latest/meta-data/tags/instance/agentbox:session":
        return read("/run/fake-imds/session", "none")
    if path == "/latest/meta-data/iam/security-credentials/":
        return ROLE
    if path == f"/latest/meta-data/iam/security-credentials/{ROLE}":
        return json.dumps(CREDENTIALS)
    return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: str):
        data = body.encode()
        self.send_response(status)
        self.send_header("content-type", "text/plain")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):
        if self.path == "/latest/api/token":
            self._send(200, "fake-imds-token")
        else:
            self._send(404, "")

    def do_GET(self):
        body = lookup(self.path)
        if body is None:
            self._send(404, "")
        else:
            self._send(200, body)


if __name__ == "__main__":
    ThreadingHTTPServer(("169.254.169.254", 80), Handler).serve_forever()
