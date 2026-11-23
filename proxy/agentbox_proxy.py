"""Agent Box のプロキシ。mitmproxy のアドオンです。

役割は3つです。
1. 宛先の制限: 規則ファイルにない宛先への通信を 403 で拒否します。
2. 認証情報の差し替え: 指定した宛先へのリクエストで、指定したヘッダーに
   仮の値が入っている場合だけ、本物の値に置き換えます。本物の値は環境変数
   から読みます。仮の値が入っていないリクエストには手を加えません。
3. 記録: リクエストごとに、宛先・パス・ヘッダー名・応答の状態コードを
   JSON Lines 形式で書き出します。認証情報の値と本文は記録しません。

使い方:
    mitmdump -s agentbox_proxy.py \
        --set agentbox_rules=rules.json --set agentbox_log=flows.jsonl

規則ファイル (JSON) の項目:
    mode        "observe" は拒否せず記録だけ行います。"enforce" は拒否します。
    inject      復号して認証情報を付け足す宛先の一覧。各要素は次の項目を持ちます。
                  host         宛先のホスト名
                  header       置き換えるヘッダー名
                  prefix       値の前に付ける文字列 (例: "Bearer ")
                  secret_env   本物の値を持つ環境変数の名前
                  placeholder  Agent Box 側に置く仮の値
    allow       復号するが付け足しは行わない宛先のホスト名の一覧
    passthrough 復号せずに通す宛先のホスト名の一覧

ホスト名は完全一致です。"*.example.com" と書くと、その下位のホスト名すべてに
一致します。
"""

import json
import os
import time

from mitmproxy import ctx, http, tls

# 値を記録してよいヘッダー。認証情報を含まず、挙動の比較に必要なものだけです。
LOGGED_HEADER_VALUES = ("anthropic-beta", "anthropic-version", "user-agent", "x-app")


def _match(host: str, patterns: list[str]) -> bool:
    host = host.lower()
    for pattern in patterns:
        pattern = pattern.lower()
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]):
                return True
        elif host == pattern:
            return True
    return False


class AgentBoxProxy:
    def __init__(self) -> None:
        self.mode = "observe"
        self.inject: list[dict] = []
        self.allow: list[str] = []
        self.passthrough: list[str] = []
        self.log_path = ""

    def load(self, loader) -> None:
        loader.add_option("agentbox_rules", str, "", "規則ファイル (JSON) のパス")
        loader.add_option("agentbox_log", str, "", "記録ファイル (JSON Lines) のパス")

    def configure(self, updated) -> None:
        if "agentbox_log" in updated:
            self.log_path = ctx.options.agentbox_log
        if "agentbox_rules" in updated and ctx.options.agentbox_rules:
            with open(ctx.options.agentbox_rules, encoding="utf-8") as f:
                rules = json.load(f)
            self.mode = rules.get("mode", "observe")
            self.inject = rules.get("inject", [])
            self.allow = rules.get("allow", [])
            self.passthrough = rules.get("passthrough", [])

    # --- 判定 -----------------------------------------------------------

    def _inject_rules(self, host: str) -> list[dict]:
        return [r for r in self.inject if _match(host, [r["host"]])]

    def _is_allowed(self, host: str) -> bool:
        return (
            bool(self._inject_rules(host))
            or _match(host, self.allow)
            or _match(host, self.passthrough)
        )

    def _record(self, **fields) -> None:
        if not self.log_path:
            return
        fields["ts"] = round(time.time(), 3)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(fields, ensure_ascii=False) + "\n")

    # --- mitmproxy のフック ---------------------------------------------

    def http_connect(self, flow: http.HTTPFlow) -> None:
        """暗号化された通信の開始要求。復号する前に宛先だけで判定します。"""
        host = flow.request.host
        allowed = self._is_allowed(host)
        blocked = self.mode == "enforce" and not allowed
        self._record(event="connect", host=host, listed=allowed, blocked=blocked)
        if blocked:
            flow.response = http.Response.make(
                403, b"blocked by agent-box proxy: destination not allowed\n"
            )

    def tls_clienthello(self, data: tls.ClientHelloData) -> None:
        """passthrough の宛先は復号せず、そのまま中継します。"""
        host = data.client_hello.sni or data.context.server.address[0]
        if _match(host, self.passthrough):
            data.ignore_connection = True

    def request(self, flow: http.HTTPFlow) -> None:
        host = flow.request.host
        rules = self._inject_rules(host)
        allowed = self._is_allowed(host)

        if self.mode == "enforce" and not allowed:
            self._record(event="request", host=host, blocked=True)
            flow.response = http.Response.make(
                403, b"blocked by agent-box proxy: destination not allowed\n"
            )
            return

        injected = []
        incoming = {}
        for rule in rules:
            name = rule["header"]
            prefix = rule.get("prefix", "")
            placeholder = rule.get("placeholder", "")
            current = flow.request.headers.get(name)
            if current is None:
                incoming[name] = "absent"
            elif placeholder and current == prefix + placeholder:
                incoming[name] = "placeholder"
            else:
                incoming[name] = "other"

            # 仮の値が入っているリクエストだけを差し替えます。認証ヘッダーを
            # 持たないリクエスト (利用状況の送信など) に本物の値を足さないためです。
            if incoming[name] != "placeholder":
                continue

            secret = os.environ.get(rule["secret_env"], "")
            if not secret:
                self._record(event="request", host=host, error="secret_env not set",
                             secret_env=rule["secret_env"])
                flow.response = http.Response.make(
                    502,
                    f"agent-box proxy: environment variable {rule['secret_env']} "
                    "is not set\n".encode(),
                )
                return
            flow.request.headers[name] = prefix + secret
            injected.append(name)

        flow.metadata["agentbox"] = {
            "host": host,
            "method": flow.request.method,
            "path": flow.request.path.split("?", 1)[0],
            "header_names": sorted({k.lower() for k in flow.request.headers.keys()}),
            "header_values": {
                k: flow.request.headers[k]
                for k in LOGGED_HEADER_VALUES
                if k in flow.request.headers
            },
            "incoming": incoming,
            "injected": injected,
        }

    def response(self, flow: http.HTTPFlow) -> None:
        meta = flow.metadata.get("agentbox")
        if meta is None:
            return
        extra = {}
        # 差し替えを行ったリクエストが拒否された場合は、原因を調べるために
        # 宛先が返したエラー文の先頭だけを記録します。
        if meta["injected"] and flow.response.status_code >= 400:
            extra["error_body"] = (flow.response.get_text(strict=False) or "")[:300]
        self._record(event="request", status=flow.response.status_code, **meta, **extra)

    def error(self, flow: http.HTTPFlow) -> None:
        meta = flow.metadata.get("agentbox")
        if meta is None:
            return
        self._record(event="request", error=str(flow.error), **meta)


addons = [AgentBoxProxy()]
