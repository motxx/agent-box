"""Agent Box のプロキシ。mitmproxy のアドオンです。

役割は4つです。
1. 宛先の制限: 規則ファイルにない宛先への通信を 403 で拒否します。
2. 認証情報の付け足し: 宛先ごとに決めた付け方で、本物の認証情報を付けます。
   Agent Box が持つのは、仮の値だけです。付け方は agentbox_signers.py にあります。
3. 起動時の情報の配布: プロキシの証明書 (公開してよい部分) と、そのセッションで使える
   ロールの別名を、Agent Box に渡します。
4. 記録: リクエストごとに、宛先・パス・ヘッダー名・応答の状態コードを JSON Lines 形式で
   書き出します。AWS への要求は、セッション・ロール・サービス・操作の名前も書きます。
   認証情報の値と本文は記録しません。

使い方:
    mitmdump -s agentbox_proxy.py \
        --set agentbox_rules=rules.json --set agentbox_log=flows.jsonl

規則ファイル (JSON) の項目:
    mode          "observe" は宛先を拒否せず記録だけ行います。"enforce" は拒否します。
    destinations  復号して通す宛先の一覧。各要素は次の項目を持ちます。
                    host    宛先のホスト名
                    signer  認証情報の付け方。"bearer" か "aws"。省くと、何も付けません
                    port    宛先のポート。signer を指定した宛先だけで使います (既定 443)
                    ほかの項目は、付け方ごとに決まります (agentbox_signers.py を参照)
    passthrough   復号せずに通す宛先のホスト名の一覧
    aws           付け方 "aws" と、Parameter Store の読み取りに使う設定

ホスト名は完全一致です。"*.example.com" と書くと、その下位のホスト名すべてに
一致します。先に書いた宛先が優先されます。

認証情報を付ける宛先は、TLS で、決めたポートに向かう要求だけを扱います。それ以外の
要求は、mode が "observe" でも通しません。本物の認証情報を、暗号化されていない通信に
載せないためです。
"""

import json
import os
import time

from mitmproxy import ctx, exceptions, http, tls

from agentbox_signers import SIGNERS, Refused, RulesError

# 値を記録してよいヘッダー。認証情報を含まず、挙動の比較に必要なものだけです。
LOGGED_HEADER_VALUES = ("anthropic-beta", "anthropic-version", "user-agent", "x-app")

# プロキシが Agent Box に情報を配る、仮のホスト名。外には問い合わせません。
CA_HOST = "ca.agentbox.internal"
CA_PATH = "/ca.pem"
PROFILES_PATH = "/aws-profiles"

_RULE_KEYS = {"mode", "destinations", "passthrough", "aws"}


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


def check_rules(rules: dict) -> dict:
    """規則ファイルの形を確かめる。書き間違いを、黙って無視しない。"""
    unknown = set(rules) - _RULE_KEYS
    if unknown:
        raise RulesError(f"unknown keys: {sorted(unknown)}")
    if rules.get("mode", "observe") not in ("observe", "enforce"):
        raise RulesError(f"unknown mode: {rules['mode']!r}")
    rules.setdefault("destinations", [])
    rules.setdefault("passthrough", [])
    for destination in rules["destinations"]:
        if not destination.get("host"):
            raise RulesError("a destination has no host")
        signer = destination.get("signer")
        if signer is not None and signer not in SIGNERS:
            raise RulesError(f"{destination['host']}: unknown signer {signer!r}")
    return rules


class AgentBoxProxy:
    def __init__(self) -> None:
        self.mode = "observe"
        self.destinations: list[dict] = []
        self.passthrough: list[str] = []
        self.signers: dict = {}
        self.log_path = ""

    def load(self, loader) -> None:
        loader.add_option("agentbox_rules", str, "", "規則ファイル (JSON) のパス")
        loader.add_option("agentbox_log", str, "", "記録ファイル (JSON Lines) のパス")

    def configure(self, updated) -> None:
        if "agentbox_log" in updated:
            self.log_path = ctx.options.agentbox_log
        if "agentbox_rules" in updated and ctx.options.agentbox_rules:
            try:
                with open(ctx.options.agentbox_rules, encoding="utf-8") as f:
                    self.apply_rules(json.load(f))
            except (OSError, ValueError, RulesError) as error:
                raise exceptions.OptionsError(f"agentbox_rules: {error}") from error

    def apply_rules(self, rules: dict) -> None:
        rules = check_rules(rules)
        self.signers = {name: signer(rules) for name, signer in SIGNERS.items()}
        self.mode = rules.get("mode", "observe")
        self.destinations = rules["destinations"]
        self.passthrough = rules["passthrough"]

    # --- 判定 -----------------------------------------------------------

    def _destination(self, host: str) -> dict | None:
        for destination in self.destinations:
            if _match(host, [destination["host"]]):
                return destination
        return None

    def _is_allowed(self, host: str) -> bool:
        return self._destination(host) is not None or _match(host, self.passthrough)

    def _record(self, **fields) -> None:
        if not self.log_path:
            return
        fields["ts"] = round(time.time(), 3)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(fields, ensure_ascii=False) + "\n")

    def _ca_certificate(self) -> bytes:
        path = os.path.join(os.path.expanduser(ctx.options.confdir), "mitmproxy-ca-cert.pem")
        with open(path, "rb") as f:
            return f.read()

    async def _profiles(self, client_ip: str) -> http.Response:
        """送り元のセッションで使える、ロールの別名の一覧。"""
        signer = self.signers.get("aws")
        try:
            body = await signer.profiles(client_ip) if signer else {"region": None, "profiles": []}
        except Refused as refused:
            return http.Response.make(refused.status, f"agent-box proxy: {refused}\n".encode())
        return http.Response.make(200, json.dumps(body), {"content-type": "application/json"})

    # --- mitmproxy のフック ---------------------------------------------

    def http_connect(self, flow: http.HTTPFlow) -> None:
        """暗号化された通信の開始要求。復号する前に宛先だけで判定します。"""
        host = flow.request.host
        allowed = self._is_allowed(host)
        blocked = self.mode == "enforce" and not allowed
        self._record(event="connect", host=host, listed=allowed, blocked=blocked,
                     client=flow.client_conn.peername[0])
        if blocked:
            flow.response = http.Response.make(
                403, b"blocked by agent-box proxy: destination not allowed\n"
            )

    def tls_clienthello(self, data: tls.ClientHelloData) -> None:
        """passthrough の宛先は復号せず、そのまま中継します。"""
        host = data.client_hello.sni or data.context.server.address[0]
        if _match(host, self.passthrough):
            data.ignore_connection = True

    async def request(self, flow: http.HTTPFlow) -> None:
        request = flow.request
        host = request.host
        client_ip = flow.client_conn.peername[0]
        base = {
            "event": "request",
            "host": host,
            "client": client_ip,
            "method": request.method,
            "path": request.path.split("?", 1)[0],
        }

        # プロキシの証明書の配布。暗号化の前に受け取るものなので、平文で渡す。
        if request.scheme == "http" and host == CA_HOST and request.pretty_host == CA_HOST:
            if request.method == "GET" and request.path == CA_PATH:
                flow.response = http.Response.make(
                    200, self._ca_certificate(), {"content-type": "application/x-pem-file"}
                )
            elif request.method == "GET" and request.path == PROFILES_PATH:
                flow.response = await self._profiles(client_ip)
            else:
                flow.response = http.Response.make(404, b"agent-box proxy: not found\n")
            self._record(**base, status=flow.response.status_code, served=request.path)
            return

        destination = self._destination(host)
        if destination is None and self.mode == "enforce" and not _match(host, self.passthrough):
            self._record(**base, blocked=True)
            flow.response = http.Response.make(
                403, b"blocked by agent-box proxy: destination not allowed\n"
            )
            return

        signed = {}
        if destination is not None and destination.get("signer"):
            try:
                if request.scheme != "https" or request.port != destination.get("port", 443):
                    raise Refused("credentials are only added to TLS on the expected port")
                if request.pretty_host.lower() != host.lower():
                    raise Refused("the Host header does not match the destination")
                signer = self.signers[destination["signer"]]
                signed = await signer.sign(flow, destination, client_ip)
            except Refused as refused:
                self._record(**base, refused=str(refused), **refused.fields)
                flow.response = http.Response.make(
                    refused.status, f"agent-box proxy: {refused}\n".encode()
                )
                return

        flow.metadata["agentbox"] = {
            **base,
            "header_names": sorted({k.lower() for k in request.headers.keys()}),
            "header_values": {
                k: request.headers[k] for k in LOGGED_HEADER_VALUES if k in request.headers
            },
            **signed,
        }

    def response(self, flow: http.HTTPFlow) -> None:
        meta = flow.metadata.get("agentbox")
        if meta is None:
            return
        extra = {}
        if flow.response.status_code >= 400:
            if meta.get("resigned"):
                # AWS のエラーは、種類だけを記録する。本文は記録しない。
                kind = flow.response.headers.get("x-amzn-errortype")
                if kind:
                    extra["error_type"] = kind.split(":", 1)[0][:100]
            elif meta.get("injected"):
                # 差し替えを行ったリクエストが拒否された場合は、原因を調べるために
                # 宛先が返したエラー文の先頭だけを記録します。
                extra["error_body"] = (flow.response.get_text(strict=False) or "")[:300]
        self._record(status=flow.response.status_code, **meta, **extra)

    def error(self, flow: http.HTTPFlow) -> None:
        meta = flow.metadata.get("agentbox")
        if meta is None:
            return
        self._record(error=str(flow.error), **meta)


addons = [AgentBoxProxy()]
