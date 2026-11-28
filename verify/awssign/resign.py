"""AWS への要求を、プロキシが持つ認証情報で署名し直す mitmproxy 用の処理 (検証用)。

Agent Box は、仮の認証情報で AWS を呼ぶ。この処理は、通信を復号し、付いてきた署名を捨てて、
プロキシが持つ本物の認証情報で署名を付け直す。本物の認証情報は、Agent Box に渡らない。

扱えない要求は、通さずに失敗させる。署名のない要求、URL に署名を埋め込んだ要求、
決めたリージョンやサービス以外への要求が、これにあたる。

設定 (環境変数):
  AGENTBOX_SIGN_REGION    通すリージョン (必須)
  AGENTBOX_SIGN_SERVICES  通すサービスの署名上の名前。カンマ区切り
  AGENTBOX_SIGN_LOG       記録の書き出し先 (JSON Lines)。認証情報の値と本文は、記録しない
  AWS_PROFILE など        署名に使う本物の認証情報。botocore の通常の探し方に従う

使い方:
  mitmdump -s resign.py
"""

import json
import os
import re
import time

import botocore.session
from botocore.auth import S3SigV4Auth, SigV4Auth
from botocore.awsrequest import AWSRequest
from mitmproxy import http

DEFAULT_SERVICES = "sts,logs,monitoring,s3,sqs,ec2,ssm"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"

# 付いてきた署名から、署名の範囲 (日付、リージョン、サービス) を読む。
_SCOPE = re.compile(
    r"^AWS4-HMAC-SHA256 Credential=([^/,\s]+)/\d{8}/([a-z0-9-]+)/([a-z0-9-]+)/aws4_request,"
)

# 署名し直す前に捨てるヘッダー。付いてきた認証情報と、それに基づく値。
_DROP = ("authorization", "x-amz-security-token", "x-amz-date", "x-amz-content-sha256")


class Refused(Exception):
    """通さない要求。メッセージは、Agent Box に返す。"""


class _S3Signer(S3SigV4Auth):
    """S3 用。通信は TLS で守られているので、本文は署名の対象にしない。"""

    def payload(self, request):
        return UNSIGNED_PAYLOAD


def decode_aws_chunked(data: bytes) -> tuple[bytes, dict[str, str]]:
    """aws-chunked の本文から、元の本文と、末尾に付いた値を取り出す。

    SDK は、S3 への送信で、本文を小分けにし、小分けごとの署名や、末尾の検査用の値を挟む。
    小分けごとの署名は、付いてきた認証情報に基づくので、署名し直した後は使えない。
    """
    body = bytearray()
    position = 0
    while True:
        end = data.index(b"\r\n", position)
        size = int(data[position:end].split(b";", 1)[0], 16)
        position = end + 2
        if size == 0:
            break
        body += data[position : position + size]
        position += size
        if data[position : position + 2] != b"\r\n":
            raise ValueError("malformed aws-chunked body")
        position += 2
    trailers = {}
    for line in data[position:].split(b"\r\n"):
        if line:
            name, _, value = line.partition(b":")
            trailers[name.decode("ascii").strip().lower()] = value.decode("ascii").strip()
    return bytes(body), trailers


class Resigner:
    def __init__(self) -> None:
        self.region = os.environ["AGENTBOX_SIGN_REGION"]
        services = os.environ.get("AGENTBOX_SIGN_SERVICES", DEFAULT_SERVICES)
        self.services = {name.strip() for name in services.split(",") if name.strip()}
        self.log_path = os.environ.get("AGENTBOX_SIGN_LOG")
        self.credentials = botocore.session.Session().get_credentials()
        if self.credentials is None:
            raise RuntimeError("署名に使う認証情報が見つかりません")
        # 手元の試験用。署名した後の要求を、本物の AWS の代わりに、この宛先へ送る。
        self.test_upstream = os.environ.get("AGENTBOX_SIGN_TEST_UPSTREAM")

    def _record(self, **fields) -> None:
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as output:
                output.write(json.dumps({"time": time.time(), **fields}) + "\n")

    def _allowed_host(self, host: str) -> bool:
        return host.endswith(f".{self.region}.amazonaws.com")

    def http_connect(self, flow: http.HTTPFlow) -> None:
        if not self._allowed_host(flow.request.host):
            self._record(event="connect", host=flow.request.host, refused="destination")
            flow.response = http.Response.make(403, b"agent-box proxy: destination not allowed\n")

    def request(self, flow: http.HTTPFlow) -> None:
        request = flow.request
        host = request.pretty_host
        entry = {"event": "request", "host": host, "method": request.method,
                 "path": request.path.split("?", 1)[0]}
        try:
            entry.update(self._resign(request, host))
        except Refused as reason:
            self._record(**entry, refused=str(reason))
            flow.response = http.Response.make(403, f"agent-box proxy: {reason}\n".encode())
            return
        flow.metadata["agentbox"] = entry

        if self.test_upstream:
            upstream_host, _, upstream_port = self.test_upstream.partition(":")
            request.scheme = "http"
            request.host = upstream_host
            request.port = int(upstream_port)
            request.headers["Host"] = host

    def _resign(self, request: http.Request, host: str) -> dict:
        if not self._allowed_host(host):
            raise Refused("destination not allowed")
        if "x-amz-signature" in request.path.lower():
            raise Refused("requests signed in the URL are not supported")
        match = _SCOPE.match(request.headers.get("authorization", ""))
        if match is None:
            raise Refused("request is not signed with AWS Signature Version 4")
        incoming_key, region, service = match.groups()
        if region != self.region:
            raise Refused(f"region {region} is not allowed")
        if service not in self.services:
            raise Refused(f"service {service} is not allowed")

        body = request.raw_content or b""
        encoding = request.headers.get("content-encoding", "")
        declared = request.headers.get("x-amz-content-sha256", "")
        chunked = "aws-chunked" in encoding.lower() or declared.startswith("STREAMING-")
        for name in _DROP:
            request.headers.pop(name, None)

        if chunked:
            expected = request.headers.pop("x-amz-decoded-content-length", None)
            request.headers.pop("x-amz-trailer", None)
            try:
                body, trailers = decode_aws_chunked(body)
            except (ValueError, UnicodeDecodeError) as error:
                raise Refused("malformed aws-chunked body") from error
            if expected is not None and int(expected) != len(body):
                raise Refused("aws-chunked body length mismatch")
            # 末尾に付いていた検査用の値は、ヘッダーに移す。AWS が、本文と照らして確かめる。
            for name, value in trailers.items():
                if name.startswith("x-amz-checksum-"):
                    request.headers[name] = value
            remaining = [part.strip() for part in encoding.split(",")
                         if part.strip() and part.strip().lower() != "aws-chunked"]
            if remaining:
                request.headers["content-encoding"] = ",".join(remaining)
            else:
                request.headers.pop("content-encoding", None)
            # 本文の長さが分かったので、長さを明示して送る。S3 は、小分けの転送だけでは受け付けない。
            request.raw_content = body
            request.headers.pop("transfer-encoding", None)
            request.headers["content-length"] = str(len(body))

        # 署名の対象にするヘッダー。転送の途中で変わりうるものは、含めない。
        signed = {
            name: value
            for name, value in request.headers.items()
            if name.lower() in ("content-type", "content-md5") or name.lower().startswith("x-amz-")
        }
        signer_class = _S3Signer if service == "s3" else SigV4Auth
        signer = signer_class(self.credentials.get_frozen_credentials(), service, self.region)
        aws_request = AWSRequest(
            method=request.method, url=f"https://{host}{request.path}", data=body, headers=signed
        )
        signer.add_auth(aws_request)
        for name in ("Authorization", "X-Amz-Date", "X-Amz-Security-Token", "X-Amz-Content-SHA256"):
            if name in aws_request.headers:
                request.headers[name] = aws_request.headers[name]

        return {"service": service, "region": region, "resigned": True,
                "decoded_chunks": chunked, "incoming_key_length": len(incoming_key)}

    def response(self, flow: http.HTTPFlow) -> None:
        entry = flow.metadata.get("agentbox")
        if entry is not None:
            self._record(**entry, status=flow.response.status_code)

    def error(self, flow: http.HTTPFlow) -> None:
        entry = flow.metadata.get("agentbox")
        if entry is not None:
            self._record(**entry, error=str(flow.error))


addons = [Resigner()]
