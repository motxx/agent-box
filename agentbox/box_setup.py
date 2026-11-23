"""Agent Box の起動時に、1回だけ動く準備。管理者の権限で動きます。

EC2 の起動時の情報と目印から設定を読み、エージェント用の環境変数のファイルと、
プロキシの証明書を含む証明書の束を作ります。本物の認証情報は扱いません。

EC2 の起動時の情報 (user data) は、次の形の JSON です。

  {
    "region": "ap-northeast-1",
    "proxy_url": "http://10.0.0.10:8080",
    "queue_prefix": "agentbox-s",
    "outbox_url": "https://sqs.../agentbox-outbox.fifo",
    "ca_parameter": "/agentbox/proxy-ca"
  }

環境変数:
  AGENTBOX_RUN_DIR     出力先 (既定 /run/agentbox)
  AGENTBOX_SYSTEM_CAS  システムの証明書の束 (既定 /etc/ssl/certs/ca-certificates.crt)
"""

import json
import os
import sys
import time
from pathlib import Path

from .aws import TAG_SESSION, imds, queue_name

PLACEHOLDER = "agent-box-placeholder"


def render_env(config: dict, session: str, run_dir: str) -> dict[str, str]:
    ca = f"{run_dir}/proxy-ca.pem"
    bundle = f"{run_dir}/ca-bundle.crt"
    no_proxy = "169.254.169.254,localhost,127.0.0.1"
    return {
        "AGENTBOX_SESSION": session,
        "AGENTBOX_QUEUE_NAME": queue_name(config["queue_prefix"], session),
        "AGENTBOX_OUTBOX_URL": config["outbox_url"],
        "AWS_REGION": config["region"],
        "AWS_DEFAULT_REGION": config["region"],
        # 外向きの通信は、すべてプロキシを通す。
        "HTTPS_PROXY": config["proxy_url"],
        "https_proxy": config["proxy_url"],
        "HTTP_PROXY": config["proxy_url"],
        "http_proxy": config["proxy_url"],
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
        # プロキシの証明書を信頼させる。証明書の検証は無効にしない。
        "NODE_EXTRA_CA_CERTS": ca,
        "SSL_CERT_FILE": bundle,
        "NIX_SSL_CERT_FILE": bundle,
        "CURL_CA_BUNDLE": bundle,
        "GIT_SSL_CAINFO": bundle,
        "REQUESTS_CA_BUNDLE": bundle,
        "AWS_CA_BUNDLE": bundle,
        # 仮の値。プロキシが、本物の値に差し替える。
        "CLAUDE_CODE_OAUTH_TOKEN": PLACEHOLDER,
        "DISABLE_AUTOUPDATER": "1",
        # 利用状況とエラーの報告は送らない。送信先は、プロキシでも拒否している。
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    }


def format_env_file(env: dict[str, str]) -> str:
    for key, value in env.items():
        if any(c in value for c in "\n\"'\\$` "):
            raise ValueError(f"unsupported character in {key}")
    return "".join(f"{key}={value}\n" for key, value in env.items())


def fetch_proxy_ca(config: dict, attempts: int = 60) -> str:
    """プロキシの証明書を取得する。プロキシを通るが、AWS への通信は復号されない。"""
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "ssm",
        region_name=config["region"],
        config=Config(proxies={"https": config["proxy_url"]}, retries={"max_attempts": 2}),
    )
    last_error: Exception | None = None
    for _ in range(attempts):
        try:
            value = client.get_parameter(Name=config["ca_parameter"])["Parameter"]["Value"]
            if "BEGIN CERTIFICATE" in value:
                return value
            last_error = RuntimeError("the proxy has not published its certificate yet")
            time.sleep(5)
        except Exception as error:  # プロキシの起動を待つ
            last_error = error
            time.sleep(5)
    raise RuntimeError(f"could not fetch the proxy certificate: {last_error!r}")


def main() -> int:
    run_dir = Path(os.environ.get("AGENTBOX_RUN_DIR", "/run/agentbox"))
    system_cas = Path(os.environ.get("AGENTBOX_SYSTEM_CAS", "/etc/ssl/certs/ca-certificates.crt"))
    run_dir.mkdir(parents=True, exist_ok=True)

    config = json.loads(imds("user-data"))
    session = imds(f"meta-data/tags/instance/{TAG_SESSION}")

    ca = fetch_proxy_ca(config)
    (run_dir / "proxy-ca.pem").write_text(ca)
    (run_dir / "ca-bundle.crt").write_text(system_cas.read_text() + "\n" + ca)
    (run_dir / "env").write_text(format_env_file(render_env(config, session, str(run_dir))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
