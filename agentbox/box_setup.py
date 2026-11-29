"""Agent Box の起動時に、1回だけ動く準備。管理者の権限で動きます。

EC2 の起動時の情報と目印から設定を読み、エージェント用の環境変数のファイルと、
プロキシの証明書を含む証明書の束を作ります。本物の認証情報は扱いません。

EC2 の起動時の情報 (user data) は、次の形の JSON です。

  {
    "region": "ap-northeast-1",
    "proxy_url": "http://10.0.0.10:8080",
    "queue_prefix": "agentbox-s",
    "outbox_url": "https://sqs.../agentbox-outbox.fifo",
    "idle_seconds": 900,
    "runner": "codex"
  }

idle_seconds と runner は省けます。省くと、中継の既定の値を使います。runner は、動かす
エージェント ("claude" か "codex") です。

環境変数:
  AGENTBOX_RUN_DIR     出力先 (既定 /run/agentbox)
  AGENTBOX_SYSTEM_CAS  システムの証明書の束 (既定 /etc/ssl/certs/ca-certificates.crt)
"""

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from .aws import TAG_SESSION, imds, queue_name

PLACEHOLDER = "agent-box-placeholder"
# Codex は、"at-" で始まる値だけをアクセストークンとして扱う。
CODEX_PLACEHOLDER = "at-" + PLACEHOLDER

RUNNERS = ("claude", "codex")

# プロキシが、自分の証明書を配る場所。プロキシの中だけで通じる、仮のホスト名。
PROXY_CA_URL = "http://ca.agentbox.internal/ca.pem"
# プロキシが、このセッションで使えるロールの別名を知らせる場所。
PROXY_PROFILES_URL = "http://ca.agentbox.internal/aws-profiles"

_PROFILE = re.compile(r"^[a-z0-9-]{1,32}$")


def render_env(config: dict, session: str, run_dir: str) -> dict[str, str]:
    ca = f"{run_dir}/proxy-ca.pem"
    bundle = f"{run_dir}/ca-bundle.crt"
    no_proxy = "169.254.169.254,localhost,127.0.0.1"
    env = {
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
        # ロールごとのプロファイル。中身は、仮の認証情報だけ。
        "AWS_CONFIG_FILE": f"{run_dir}/aws-config",
        # 仮の値。プロキシが、本物の値に差し替える。AWS への要求は、プロキシが署名し直す。
        "CLAUDE_CODE_OAUTH_TOKEN": PLACEHOLDER,
        "CODEX_ACCESS_TOKEN": CODEX_PLACEHOLDER,
        "AWS_ACCESS_KEY_ID": PLACEHOLDER,
        "AWS_SECRET_ACCESS_KEY": PLACEHOLDER,
        "DISABLE_AUTOUPDATER": "1",
        # 利用状況とエラーの報告は送らない。送信先は、プロキシでも拒否している。
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
    }
    if "idle_seconds" in config:
        env["AGENTBOX_IDLE_SECONDS"] = str(int(config["idle_seconds"]))
    if "runner" in config:
        if config["runner"] not in RUNNERS:
            raise ValueError(f"unknown runner: {config['runner']!r}")
        env["AGENTBOX_RUNNER"] = config["runner"]
    return env


def format_env_file(env: dict[str, str]) -> str:
    for key, value in env.items():
        if any(c in value for c in "\n\"'\\$` "):
            raise ValueError(f"unsupported character in {key}")
    return "".join(f"{key}={value}\n" for key, value in env.items())


def fetch_proxy_ca(config: dict, attempts: int = 60, delay: float = 5) -> str:
    """プロキシの証明書 (公開してよい部分) を、プロキシ自身から受け取る。

    暗号化の前に受け取るものなので、平文で受け取る。届く相手は、ネットワークの規則で
    プロキシだけに限られている。
    """
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": config["proxy_url"]})
    )
    last_error: Exception | None = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(delay)
        try:
            value = opener.open(PROXY_CA_URL, timeout=10).read().decode("ascii")
        except Exception as error:  # プロキシの起動を待つ
            last_error = error
            continue
        if "BEGIN CERTIFICATE" in value and "PRIVATE KEY" not in value:
            return value
        last_error = RuntimeError("the proxy did not return a certificate")
    raise RuntimeError(f"could not fetch the proxy certificate: {last_error!r}")


def render_aws_config(region: str, profiles: list[str]) -> str:
    """AWS CLI と SDK のプロファイル。ロールの別名ごとに1つ。

    認証情報は、仮の値。アクセスキーの欄に、ロールの別名を入れる。プロキシが別名を読み、
    そのロールの本物の認証情報で署名し直す。
    """
    lines = []
    for name in profiles:
        if not _PROFILE.match(name):
            raise ValueError(f"invalid profile name: {name!r}")
        lines += [
            f"[profile {name}]",
            f"region = {region}",
            f"aws_access_key_id = agentbox-{name}",
            f"aws_secret_access_key = {PLACEHOLDER}",
            "",
        ]
    return "\n".join(lines)


def fetch_profiles(config: dict, attempts: int = 10, delay: float = 3) -> list[str]:
    """このセッションで使えるロールの別名を、プロキシから受け取る。"""
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": config["proxy_url"]})
    )
    last_error: Exception | None = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(delay)
        try:
            answer = json.loads(opener.open(PROXY_PROFILES_URL, timeout=20).read())
            return [str(name) for name in answer.get("profiles", [])]
        except Exception as error:  # 起動の直後は、プロキシが送り元を特定できないことがある
            last_error = error
    raise RuntimeError(f"could not fetch the profiles: {last_error!r}")


def main() -> int:
    run_dir = Path(os.environ.get("AGENTBOX_RUN_DIR", "/run/agentbox"))
    system_cas = Path(os.environ.get("AGENTBOX_SYSTEM_CAS", "/etc/ssl/certs/ca-certificates.crt"))
    run_dir.mkdir(parents=True, exist_ok=True)

    config = json.loads(imds("user-data"))
    session = imds(f"meta-data/tags/instance/{TAG_SESSION}")

    ca = fetch_proxy_ca(config)
    (run_dir / "proxy-ca.pem").write_text(ca)
    (run_dir / "ca-bundle.crt").write_text(system_cas.read_text() + "\n" + ca)
    (run_dir / "aws-config").write_text(render_aws_config(config["region"], fetch_profiles(config)))
    (run_dir / "env").write_text(format_env_file(render_env(config, session, str(run_dir))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
