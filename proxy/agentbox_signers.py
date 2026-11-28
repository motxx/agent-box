"""宛先ごとの、認証情報の付け方。agentbox_proxy.py から使います。

付け方は2つです。規則ファイルの宛先ごとに、"signer" で選びます。

  bearer  決めたヘッダーに仮の値が入っている場合だけ、本物の値に置き換えます。
  aws     付いてきた署名 (AWS Signature Version 4) を捨てて、プロキシが引き受けた
          ロールの認証情報で、署名を付け直します。実装は agentbox_aws.py にあります。

どちらも、本物の認証情報を Agent Box に渡しません。扱えない要求は、通さずに失敗させます。

付け方を増やすときは、sign(flow, destination, client_ip) を持つクラスを足し、
SIGNERS に登録します。
"""

import asyncio
import os
import threading

from mitmproxy import http


class Refused(Exception):
    """通さない要求。メッセージは、Agent Box に返す。認証情報を含めないこと。"""

    def __init__(self, message: str, status: int = 403, **fields) -> None:
        super().__init__(message)
        self.status = status
        self.fields = fields  # 記録に足す項目


class RulesError(Exception):
    """規則ファイルの誤り。プロキシを起動させない。"""


def _uses(rules: dict, signer: str) -> list[dict]:
    return [d for d in rules["destinations"] if d.get("signer") == signer]


class BearerSigner:
    """ヘッダーの仮の値を、本物の値に置き換える。

    宛先の項目:
      header            置き換えるヘッダー名
      prefix            値の前に付く文字列 (例: "Bearer ")
      placeholder       Agent Box 側に置く仮の値
      secret_parameter  本物の値を置いた Parameter Store の名前
      secret_env        本物の値を持つ環境変数の名前 (試験用。secret_parameter の代わり)
    """

    def __init__(self, rules: dict) -> None:
        self._region = rules.get("aws", {}).get("region")
        self._secrets: dict[str, str] = {}
        self._lock = threading.Lock()
        for destination in _uses(rules, "bearer"):
            for key in ("header", "placeholder"):
                if not destination.get(key):
                    raise RulesError(f"{destination['host']}: bearer needs {key}")
            if bool(destination.get("secret_parameter")) == bool(destination.get("secret_env")):
                raise RulesError(
                    f"{destination['host']}: bearer needs exactly one of "
                    "secret_parameter and secret_env"
                )
            if destination.get("secret_parameter") and not self._region:
                raise RulesError("secret_parameter needs aws.region")

    def _secret(self, destination: dict) -> str:
        """本物の値。最初に使うときに読み、プロセスのメモリーにだけ持つ。"""
        if destination.get("secret_env"):
            value = os.environ.get(destination["secret_env"], "")
            if not value:
                raise Refused("the real credential is not configured", 502,
                              error="secret_env not set")
            return value
        name = destination["secret_parameter"]
        with self._lock:
            if name not in self._secrets:
                from agentbox_aws import read_parameter

                self._secrets[name] = read_parameter(self._region, name)
            return self._secrets[name]

    async def sign(self, flow: http.HTTPFlow, destination: dict, client_ip: str) -> dict:
        name = destination["header"]
        prefix = destination.get("prefix", "")
        current = flow.request.headers.get(name)
        if current is None:
            incoming = "absent"
        elif current == prefix + destination["placeholder"]:
            incoming = "placeholder"
        else:
            incoming = "other"
        # 仮の値が入っているリクエストだけを差し替える。認証ヘッダーを持たないリクエスト
        # (利用状況の送信など) に、本物の値を足さないため。
        if incoming != "placeholder":
            return {"incoming": {name: incoming}, "injected": []}
        secret = await asyncio.to_thread(self._secret, destination)
        flow.request.headers[name] = prefix + secret
        return {"incoming": {name: incoming}, "injected": [name]}


def _aws_signer(rules: dict):
    """AWS のライブラリは、付け方 "aws" を使う規則のときだけ読み込む。"""
    if not _uses(rules, "aws"):
        return None
    from agentbox_aws import AwsSigner

    return AwsSigner(rules)


SIGNERS = {"bearer": BearerSigner, "aws": _aws_signer}
