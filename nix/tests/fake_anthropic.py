#!/usr/bin/env python3
"""Anthropic の API の代用品。テスト用です。

- 認証情報が期待した値のときだけ、決まった答えを返します。違えば 401 を返します。
- 受け取ったリクエストの、パスと認証の結果を記録します。認証情報の値は記録しません。
- 最後の指示に SLOW:<秒数> と書いてあると、その秒数だけ待ってから答えます。
  作業の途中でエージェントが落ちた場合のテストに使います。

使い方:
  fake_anthropic.py --port 443 --token REAL --log requests.jsonl [--cert c.pem --key k.pem]
"""

import argparse
import json
import re
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANSWER = "HELLO-FROM-FAKE"
RECOVERY_MARK = "Notice from Agent Box"


def last_user_text(request: dict) -> str:
    """会話の最後にある、利用者の発言の文章。"""
    for message in reversed(request.get("messages") or []):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        return " ".join(
            block.get("text", "") for block in content or [] if isinstance(block, dict)
        )
    return ""


def sse(event: dict) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    token = ""
    log_path = ""

    def log_message(self, *args):
        pass

    def _record(self, **fields):
        with open(self.log_path, "a", encoding="utf-8") as file:
            file.write(json.dumps(fields) + "\n")

    def _json(self, status: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b""
        path = self.path.split("?")[0]
        authorized = self.headers.get("authorization") == f"Bearer {self.token}"

        if path != "/v1/messages" or self.command != "POST":
            self._record(method=self.command, path=path, authorized=authorized)
            return self._json(404, {"type": "error", "error": {"type": "not_found_error", "message": "not found"}})

        request = json.loads(raw or b"{}")
        text = last_user_text(request)
        slow = re.search(r"SLOW:(\d+)", text)
        delay = int(slow.group(1)) if slow else 0
        self._record(
            method=self.command,
            path=path,
            authorized=authorized,
            messages=len(request.get("messages") or []),
            recovery=RECOVERY_MARK in text,
            delay=delay,
        )
        if not authorized:
            return self._json(401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid bearer token"}})
        time.sleep(delay)

        model = request.get("model", "claude-test")
        message = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        if not request.get("stream"):
            message["content"] = [{"type": "text", "text": ANSWER}]
            message["stop_reason"] = "end_turn"
            return self._json(200, message)

        events = [
            {"type": "message_start", "message": message},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ANSWER}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 5}},
            {"type": "message_stop"},
        ]
        data = b"".join(sse(event) for event in events)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_HEAD = _handle


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--cert")
    parser.add_argument("--key")
    options = parser.parse_args()

    Handler.token = options.token
    Handler.log_path = options.log
    server = ThreadingHTTPServer((options.host, options.port), Handler)
    if options.cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(options.cert, options.key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
