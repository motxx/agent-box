"""手元の試験用の、AWS の代わり。届いた要求の署名を、仕様どおりに自分で計算し直して確かめる。

署名の計算は、botocore を使わずに書いてある。プロキシの署名 (botocore を使う) と、
別の実装で突き合わせるため。結果は、1件ごとに JSON Lines で書き出す。

使い方:
  python3 fake_aws.py <ポート> <結果の書き出し先>
環境変数 EXPECT_ACCESS_KEY、EXPECT_SECRET_KEY、EXPECT_TOKEN に、プロキシが持つ認証情報を渡す。
"""

import hashlib
import hmac
import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote

ACCESS_KEY = os.environ["EXPECT_ACCESS_KEY"]
SECRET_KEY = os.environ["EXPECT_SECRET_KEY"]
TOKEN = os.environ.get("EXPECT_TOKEN", "")
AUTH = re.compile(
    r"^AWS4-HMAC-SHA256 Credential=([^/]+)/(\d{8})/([^/]+)/([^/]+)/aws4_request, "
    r"SignedHeaders=([^,]+), Signature=([0-9a-f]{64})$"
)


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def _encode(value: str) -> str:
    return quote(value, safe="-_.~")


def verify(method: str, raw_path: str, headers, body: bytes) -> dict:
    result = {"method": method, "path": raw_path.split("?", 1)[0], "host": headers.get("Host")}
    match = AUTH.match(headers.get("Authorization", ""))
    if match is None:
        return {**result, "ok": False, "reason": "no SigV4 authorization header"}
    access_key, date, region, service, signed_headers, signature = match.groups()
    result.update(service=service, region=region)
    if access_key != ACCESS_KEY:
        return {**result, "ok": False, "reason": "signed with an unexpected access key"}
    if TOKEN and headers.get("X-Amz-Security-Token") != TOKEN:
        return {**result, "ok": False, "reason": "unexpected session token"}

    path, _, query = raw_path.partition("?")
    if service == "s3":
        canonical_path = path
    else:
        canonical_path = "/".join(_encode(segment) for segment in path.split("/"))
    pairs = []
    for item in filter(None, query.split("&")):
        name, _, value = item.partition("=")
        pairs.append((_encode(unquote(name)), _encode(unquote(value))))
    canonical_query = "&".join(f"{name}={value}" for name, value in sorted(pairs))

    names = signed_headers.split(";")
    canonical_headers = ""
    for name in names:
        value = headers.get(name)
        if value is None:
            return {**result, "ok": False, "reason": f"signed header {name} is missing"}
        canonical_headers += f"{name}:{' '.join(value.split())}\n"
    payload_hash = headers.get("X-Amz-Content-SHA256") or hashlib.sha256(body).hexdigest()
    canonical = "\n".join(
        [method, canonical_path, canonical_query, canonical_headers, signed_headers, payload_hash]
    )
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", headers.get("X-Amz-Date", ""), scope,
         hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = _hmac(_hmac(_hmac(_hmac(("AWS4" + SECRET_KEY).encode(), date), region), service),
                "aws4_request")
    expected = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()

    result.update(
        ok=hmac.compare_digest(expected, signature),
        signed_headers=names,
        payload_hash=payload_hash if len(payload_hash) < 40 else "sha256",
        body_bytes=len(body),
        body_sha256=hashlib.sha256(body).hexdigest(),
        content_encoding=headers.get("Content-Encoding"),
        has_decoded_length=headers.get("X-Amz-Decoded-Content-Length") is not None,
        transfer_encoding=headers.get("Transfer-Encoding"),
        checksum_headers=sorted(n.lower() for n in headers if n.lower().startswith("x-amz-checksum-")),
    )
    if not result["ok"]:
        result["reason"] = "signature mismatch"
    return result


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    output = None

    def _handle(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        result = verify(self.command, self.path, self.headers, body)
        with open(self.output, "a", encoding="utf-8") as output:
            output.write(json.dumps(result) + "\n")
        status = 200 if result["ok"] else 403
        if "uploads" in self.path and self.command == "POST" and "uploadId" not in self.path:
            payload = (b'<?xml version="1.0"?><InitiateMultipartUploadResult><Bucket>b</Bucket>'
                       b"<Key>k</Key><UploadId>test-upload</UploadId></InitiateMultipartUploadResult>")
        elif "uploadId" in self.path and self.command == "POST":
            payload = (b'<?xml version="1.0"?><CompleteMultipartUploadResult><Bucket>b</Bucket>'
                       b"<Key>k</Key><ETag>\"etag\"</ETag></CompleteMultipartUploadResult>")
        elif result.get("service") == "s3":
            payload = b""
        elif result.get("service") == "sts":
            payload = (b"<GetCallerIdentityResponse><GetCallerIdentityResult><Arn>arn:aws:iam::"
                       b"000000000000:user/fake</Arn><UserId>fake</UserId><Account>000000000000"
                       b"</Account></GetCallerIdentityResult></GetCallerIdentityResponse>")
        else:
            payload = b"{}"
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("ETag", '"etag"')
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _handle

    def log_message(self, *arguments) -> None:
        pass


if __name__ == "__main__":
    Handler.output = sys.argv[2]
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
