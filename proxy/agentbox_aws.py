"""付け方 "aws" の実装。AWS への要求を、プロキシが引き受けたロールの認証情報で署名し直します。

Agent Box は、仮の認証情報で AWS を呼びます。プロキシは、通信を復号し、付いてきた署名を
捨てて、署名を付け直します。本物の認証情報は、Agent Box に渡りません。

どの Agent Box からの要求かは、送り元のアドレスから、プロキシが AWS に問い合わせて求めます。
"""

import asyncio
import json
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass

import botocore.session
from botocore.auth import S3SigV4Auth, SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.config import Config
from botocore.credentials import ReadOnlyCredentials
from botocore.exceptions import BotoCoreError, ClientError
from mitmproxy import http

from agentbox_signers import Refused, RulesError, _uses

TAG_SESSION = "agentbox:session"
TAG_PRESET = "agentbox:preset"

# 仮の認証情報のうち、ロールの別名を表すもの。"agentbox-dev" なら、別名は "dev"。
ALIAS_PREFIX = "agentbox-"

_SESSION = re.compile(r"^[A-Za-z0-9-]{1,40}$")
_INSTANCE = re.compile(r"^i-[0-9a-f]{8,32}$")
_NAME = re.compile(r"^[a-z0-9-]{1,32}$")
_OPERATION = re.compile(r"^[A-Za-z0-9]{1,64}$")

# 別名で選ぶロールには、通さないサービス。ロールの引き受けと、権限の管理。
_NEVER_CHOSEN = frozenset({"sts", "iam", "organizations", "sso"})

# 付いてきた署名から、署名の範囲 (日付、リージョン、サービス) を読む。
_SCOPE = re.compile(
    r"^AWS4-HMAC-SHA256 Credential=([^/,\s]+)/\d{8}/([a-z0-9-]+)/([a-z0-9-]+)/aws4_request,"
)

# 署名し直す前に捨てるヘッダー。付いてきた認証情報と、それに基づく値。
_DROP = ("authorization", "x-amz-security-token", "x-amz-date", "x-amz-content-sha256")

_UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
_REFRESH_BEFORE_SECONDS = 300
_IDENTITY_TTL_SECONDS = 30


def _aws_client(service: str, region: str):
    # プロキシ自身が AWS を呼ぶときの設定。応答がないときに、ほかの要求を長く待たせない。
    config = Config(connect_timeout=5, read_timeout=15, retries={"max_attempts": 3})
    return botocore.session.get_session().create_client(service, region_name=region, config=config)


def read_parameter(region: str, name: str) -> str:
    """Parameter Store から、本物の認証情報を読む。"""
    try:
        response = _aws_client("ssm", region).get_parameter(Name=name, WithDecryption=True)
    except (BotoCoreError, ClientError) as error:
        raise Refused("the real credential could not be read", 502,
                      error=type(error).__name__) from error
    return response["Parameter"]["Value"]


@dataclass(frozen=True)
class Identity:
    """要求を出した Agent Box。"""

    instance_id: str
    session: str
    preset: str = ""  # 空は、既定の定型


class Identities:
    """要求の送り元のアドレスから、Agent Box のセッションを求める。

    Agent Box が自分で名乗る値は使わない。EC2 に付いた目印を、プロキシが AWS に問い合わせる。
    """

    def __init__(self, region: str, vpc_id: str | None) -> None:
        self._region = region
        self._vpc_id = vpc_id
        self._client = None
        self._cache: dict[str, tuple[float, Identity]] = {}
        self._lock = threading.Lock()

    def lookup(self, client_ip: str) -> Identity:
        with self._lock:
            cached = self._cache.get(client_ip)
            if cached and time.monotonic() - cached[0] < _IDENTITY_TTL_SECONDS:
                return cached[1]
            identity = self._describe(client_ip)
            self._cache[client_ip] = (time.monotonic(), identity)
            return identity

    def _describe(self, client_ip: str) -> Identity:
        if self._client is None:
            self._client = _aws_client("ec2", self._region)
        filters = [
            {"Name": "private-ip-address", "Values": [client_ip]},
            {"Name": "instance-state-name", "Values": ["pending", "running"]},
        ]
        if self._vpc_id:
            filters.append({"Name": "vpc-id", "Values": [self._vpc_id]})
        try:
            response = self._client.describe_instances(Filters=filters)
        except (BotoCoreError, ClientError) as error:
            raise Refused("the sender could not be identified", 502,
                          error=type(error).__name__) from error
        instances = [i for r in response["Reservations"] for i in r["Instances"]]
        if len(instances) != 1:
            raise Refused("the sender is not a known Agent Box", matched=len(instances))
        instance = instances[0]
        tags = {tag["Key"]: tag["Value"] for tag in instance.get("Tags", [])}
        session = tags.get(TAG_SESSION, "")
        preset = tags.get(TAG_PRESET, "")
        if not _SESSION.match(session) or not _INSTANCE.match(instance["InstanceId"]):
            raise Refused("the sender is not a known Agent Box", instance=instance["InstanceId"])
        if preset and not _NAME.match(preset):
            raise Refused("the sender has an invalid preset", instance=instance["InstanceId"])
        return Identity(instance["InstanceId"], session, preset)


class RoleCredentials:
    """ロールを引き受けて得た、一時的な認証情報。セッションごとに分けて持つ。

    ロールごとに、引き受けるときに重ねる権限 (session_policy) を指定できる。その中の
    ${session} と ${instance_id} は、要求を出した Agent Box の値に置き換える。これで、
    同じロールでも、Agent Box ごとに届く範囲が分かれる。
    """

    def __init__(self, region: str, roles: dict) -> None:
        self._region = region
        self._roles = roles
        self._client = None
        self._cache: dict[tuple, tuple[float, ReadOnlyCredentials]] = {}
        self._lock = threading.Lock()

    def get(self, role: str, identity: Identity) -> ReadOnlyCredentials:
        key = (role, identity.session, identity.instance_id)
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached[0] - time.time() > _REFRESH_BEFORE_SECONDS:
                return cached[1]
            expires, credentials = self._assume(self._roles[role], identity)
            self._cache[key] = (expires, credentials)
            return credentials

    def _assume(self, role: dict, identity: Identity) -> tuple[float, ReadOnlyCredentials]:
        if self._client is None:
            self._client = _aws_client("sts", self._region)
        arguments = {
            "RoleArn": role["arn"],
            # AWS の操作の記録 (CloudTrail) に、セッションの名前が残る。
            "RoleSessionName": f"agentbox-{identity.session}",
            "DurationSeconds": 3600,
        }
        if "session_policy" in role:
            # 置き換える値は、どちらも英数字とハイフンだけ。JSON を壊さない。
            arguments["Policy"] = (
                json.dumps(role["session_policy"], separators=(",", ":"))
                .replace("${session}", identity.session)
                .replace("${instance_id}", identity.instance_id)
            )
        try:
            issued = self._client.assume_role(**arguments)["Credentials"]
        except (BotoCoreError, ClientError) as error:
            raise Refused("credentials could not be obtained", 502,
                          error=type(error).__name__) from error
        credentials = ReadOnlyCredentials(
            issued["AccessKeyId"], issued["SecretAccessKey"], issued["SessionToken"]
        )
        return issued["Expiration"].timestamp(), credentials


class _S3Signer(S3SigV4Auth):
    """S3 用。通信は TLS で守られているので、本文は署名の対象にしない。"""

    def payload(self, request):
        return _UNSIGNED_PAYLOAD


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


def operation_name(request: http.Request, body: bytes) -> str | None:
    """操作の名前。記録のために読む。分からないときは None。"""
    name = None
    if "x-amz-target" in request.headers:
        name = request.headers["x-amz-target"].rsplit(".", 1)[-1]
    else:
        form = request.headers.get("content-type", "").startswith(
            "application/x-www-form-urlencoded"
        )
        text = body[:65536].decode("utf-8", "replace") if form else request.path.partition("?")[2]
        name = (urllib.parse.parse_qs(text).get("Action") or [None])[0]
    return name if name and _OPERATION.match(name) else None


def s3_bucket(host: str, path: str, region: str) -> str | None:
    """S3 への要求が指すバケットの名前。バケットを指さない要求は None。"""
    host = host.lower()
    suffix = f".s3.{region}.amazonaws.com"
    if host.endswith(suffix):
        return host[: -len(suffix)] or None
    if host == suffix[1:]:
        first = path.split("?", 1)[0].removeprefix("/").split("/", 1)[0]
        return urllib.parse.unquote(first) or None
    return None


def s3_copy_source_bucket(source: str) -> str | None:
    """x-amz-copy-source が指す、コピー元のバケットの名前。"""
    first = urllib.parse.unquote(source).removeprefix("/").split("/", 1)[0]
    return first or None


class AwsSigner:
    """AWS への要求を、プロキシが引き受けたロールの認証情報で署名し直す。

    宛先の項目:
      service  署名上のサービス名 (例: "sqs")。付いてきた署名の範囲と一致しない要求は通さない
      role     使うロール。規則ファイルの aws.roles の名前。省くと、要求に付いてきた仮の
               認証情報から、ロールの別名を読む ("agentbox-dev" なら "dev")。その別名が、
               送り元のセッションの定型に入っているときだけ、使う
      region   リージョン。省くと aws.region

    規則ファイルの aws の項目:
      region          リージョン
      vpc_id          Agent Box を置くネットワーク。送り元の特定を、この中に限る
      roles           別名から、次の項目への対応
                        arn             引き受けるロール
                        session_policy  引き受けるときに重ねる権限 (省略可)
                        services        このロールで使えるサービス (省くと、制限しない)
                        s3_buckets      このロールで使える S3 のバケット (省くと、S3 は使えない)
      presets         定型の名前から、使えるロールの別名の一覧への対応
      default_preset  定型を指定しないセッションに使う定型

    定型は、送り元の EC2 の目印 (agentbox:preset) から読む。
    """

    def __init__(self, rules: dict) -> None:
        settings = rules.get("aws", {})
        self._region = settings.get("region")
        self._roles = settings.get("roles", {})
        self._presets = settings.get("presets", {})
        self._default_preset = settings.get("default_preset", "")
        if not self._region:
            raise RulesError("aws destinations need aws.region")
        # 宛先に固定したロールは、別名では選べない。
        self._fixed = {d["role"] for d in _uses(rules, "aws") if "role" in d}
        for destination in _uses(rules, "aws"):
            if not destination.get("service"):
                raise RulesError(f"{destination['host']}: aws needs service")
            if "role" in destination and destination["role"] not in self._roles:
                raise RulesError(f"{destination['host']}: unknown role {destination['role']!r}")
            if "role" not in destination:
                if destination["service"] in _NEVER_CHOSEN:
                    raise RulesError(f"{destination['host']}: {destination['service']} cannot be used")
                # 全リージョン共通の宛先 (リージョンの名前を含まないホスト名) は、通さない。
                region = destination.get("region", self._region)
                if not destination["host"].lower().endswith(f".{region}.amazonaws.com"):
                    raise RulesError(f"{destination['host']}: not an API of region {region}")
        for name, role in self._roles.items():
            if not _NAME.match(name):
                raise RulesError(f"aws.roles: invalid name {name!r}")
            if not str(role.get("arn", "")).startswith("arn:"):
                raise RulesError(f"aws.roles.{name}: arn is missing")
        for name, aliases in self._presets.items():
            if not _NAME.match(name):
                raise RulesError(f"aws.presets: invalid name {name!r}")
            for alias in aliases:
                if alias not in self._roles or alias in self._fixed:
                    raise RulesError(f"aws.presets.{name}: {alias!r} cannot be chosen")
        if self._default_preset and self._default_preset not in self._presets:
            raise RulesError(f"aws.default_preset: unknown preset {self._default_preset!r}")
        self._identities = Identities(self._region, settings.get("vpc_id"))
        self._credentials = RoleCredentials(self._region, self._roles)

    def _aliases(self, identity: Identity) -> list[str]:
        """送り元のセッションが、別名で選べるロール。"""
        preset = identity.preset or self._default_preset
        if not preset:
            return []
        if preset not in self._presets:
            raise Refused(f"preset {preset} is not defined", session=identity.session)
        return self._presets[preset]

    async def profiles(self, client_ip: str) -> dict:
        """送り元の Agent Box に用意させるプロファイル。秘密の情報は含めない。"""
        identity = await asyncio.to_thread(self._identities.lookup, client_ip)
        return {"region": self._region, "profiles": self._aliases(identity)}

    async def sign(self, flow: http.HTTPFlow, destination: dict, client_ip: str) -> dict:
        request = flow.request
        service = destination["service"]
        region = destination.get("region", self._region)

        # 手間のかからない確認を、先に済ませる。
        if "x-amz-signature" in request.path.lower():
            raise Refused("requests signed in the URL are not supported")
        match = _SCOPE.match(request.headers.get("authorization", ""))
        if match is None:
            raise Refused("request is not signed with AWS Signature Version 4")
        access_key, incoming_region, incoming_service = match.groups()
        if incoming_region != region:
            raise Refused(f"region {incoming_region} is not allowed for this destination")
        if incoming_service != service:
            raise Refused(f"service {incoming_service} is not allowed for this destination")
        chosen = "role" not in destination
        if chosen:
            alias = access_key.removeprefix(ALIAS_PREFIX)
            if alias == access_key or not _NAME.match(alias):
                raise Refused("choose a role with an AWS profile (aws --profile <name>)")
        else:
            alias = destination["role"]

        identity = await asyncio.to_thread(self._identities.lookup, client_ip)
        fields = {
            "session": identity.session,
            "instance": identity.instance_id,
            "role": alias,
            "service": service,
            "region": region,
        }
        try:
            if chosen and alias not in self._aliases(identity):
                raise Refused(f"role {alias} is not available in this session")
            role = self._roles[alias]
            if "services" in role and service not in role["services"]:
                raise Refused(f"service {service} is not allowed for role {alias}")
            if service == "s3":
                bucket = s3_bucket(request.pretty_host, request.path, region)
                buckets = role.get("s3_buckets", [])
                if bucket is None or bucket not in buckets:
                    raise Refused(f"this S3 bucket is not allowed for role {alias}")
                # コピーは、宛先のバケットへの要求で、別のバケットを読む。
                source = request.headers.get("x-amz-copy-source")
                if source is not None and s3_copy_source_bucket(source) not in buckets:
                    raise Refused(f"this S3 bucket is not allowed for role {alias}")
            credentials = await asyncio.to_thread(self._credentials.get, alias, identity)
            body = self._prepare_body(request)
        except Refused as refused:
            refused.fields = {**fields, **refused.fields}
            raise
        fields["operation"] = operation_name(request, body)

        # 署名の対象にするヘッダー。転送の途中で変わりうるものは、含めない。
        signed = {
            name: value
            for name, value in request.headers.items()
            if name.lower() in ("content-type", "content-md5") or name.lower().startswith("x-amz-")
        }
        signer = (_S3Signer if service == "s3" else SigV4Auth)(credentials, service, region)
        aws_request = AWSRequest(
            method=request.method,
            url=f"https://{request.pretty_host}{request.path}",
            data=body,
            headers=signed,
        )
        signer.add_auth(aws_request)
        for name in ("Authorization", "X-Amz-Date", "X-Amz-Security-Token", "X-Amz-Content-SHA256"):
            if name in aws_request.headers:
                request.headers[name] = aws_request.headers[name]
        fields["resigned"] = True
        return fields

    @staticmethod
    def _prepare_body(request: http.Request) -> bytes:
        """付いてきた認証情報に基づく値を取り除き、署名する本文を返す。"""
        body = request.raw_content or b""
        encoding = request.headers.get("content-encoding", "")
        declared = request.headers.get("x-amz-content-sha256", "")
        chunked = "aws-chunked" in encoding.lower() or declared.startswith("STREAMING-")
        for name in _DROP:
            request.headers.pop(name, None)
        if not chunked:
            return body

        expected = request.headers.pop("x-amz-decoded-content-length", None)
        request.headers.pop("x-amz-trailer", None)
        try:
            body, trailers = decode_aws_chunked(body)
            if expected is not None and int(expected) != len(body):
                raise ValueError("length mismatch")
        except (ValueError, UnicodeDecodeError) as error:
            raise Refused("malformed aws-chunked body") from error
        # 末尾に付いていた検査用の値は、ヘッダーに移す。AWS が、本文と照らして確かめる。
        for name, value in trailers.items():
            if name.startswith("x-amz-checksum-"):
                request.headers[name] = value
        remaining = [
            part.strip()
            for part in encoding.split(",")
            if part.strip() and part.strip().lower() != "aws-chunked"
        ]
        if remaining:
            request.headers["content-encoding"] = ",".join(remaining)
        else:
            request.headers.pop("content-encoding", None)
        # 本文の長さが分かったので、長さを明示して送る。S3 は、小分けの転送だけでは受け付けない。
        request.raw_content = body
        request.headers.pop("transfer-encoding", None)
        request.headers["content-length"] = str(len(body))
        return body
