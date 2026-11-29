"""AWS に触る部分。判断は含めません。"""

import hashlib
import json
import re
import urllib.request

from .ports import (
    BoxState,
    BoxStatus,
    Completion,
    EventKind,
    InboxEvent,
    Instruction,
    Received,
    SessionRecord,
)

TAG_SESSION = "agentbox:session"
TAG_RECV = "agentbox:recv"
TAG_BUSY = "agentbox:busy"
TAG_PRESET = "agentbox:preset"

_SESSION_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,40}$")
_PRESET_PATTERN = re.compile(r"^[a-z0-9-]{0,32}$")
_MAX_ANSWER_BYTES = 200_000  # 待ち行列の1件の上限より小さくする


def check_session(session: str) -> str:
    if not _SESSION_PATTERN.match(session):
        raise ValueError(f"invalid session name: {session!r}")
    return session


def check_preset(preset: str) -> str:
    """定型の名前。空は、既定の定型。"""
    if not _PRESET_PATTERN.match(preset):
        raise ValueError(f"invalid preset name: {preset!r}")
    return preset


def queue_name(prefix: str, session: str) -> str:
    return f"{prefix}-{check_session(session)}.fifo"


# --- 受信箱の件の形式 ---


def encode_inbox_event(event: InboxEvent) -> str:
    return json.dumps(
        {
            "kind": event.kind.value,
            "session": event.session,
            "event_id": event.event_id,
            "text": event.text,
            "preset": check_preset(event.preset),
        },
        ensure_ascii=False,
    )


def decode_inbox_event(body: str) -> InboxEvent:
    item = json.loads(body)
    return InboxEvent(
        EventKind(item["kind"]),
        check_session(item["session"]),
        item.get("event_id", ""),
        item.get("text", ""),
        check_preset(item.get("preset", "")),
    )


# --- 管理が使うもの ---


class DynamoSessionStore:
    def __init__(self, dynamodb_client, table: str) -> None:
        self._client = dynamodb_client
        self._table = table

    def get(self, session: str) -> SessionRecord:
        response = self._client.get_item(
            TableName=self._table, Key={"session": {"S": session}}, ConsistentRead=True
        )
        item = response.get("Item")
        if not item:
            return SessionRecord()
        return SessionRecord(
            int(item["last_sent"]["N"]),
            item["last_sent_id"]["S"],
            item.get("preset", {}).get("S", ""),
            item.get("first_id", {}).get("S", ""),
            item.get("deleting", {}).get("BOOL", False),
        )

    def put(self, session: str, record: SessionRecord) -> None:
        item = {
            "session": {"S": session},
            "last_sent": {"N": str(record.last_sent)},
            "last_sent_id": {"S": record.last_sent_id},
        }
        if record.preset:
            item["preset"] = {"S": record.preset}
        if record.first_id:
            item["first_id"] = {"S": record.first_id}
        if record.deleting:
            item["deleting"] = {"BOOL": True}
        self._client.put_item(TableName=self._table, Item=item)

    def remove(self, session: str) -> None:
        self._client.delete_item(TableName=self._table, Key={"session": {"S": session}})

    def sessions(self) -> list[str]:
        names: list[str] = []
        for page in self._client.get_paginator("scan").paginate(
            TableName=self._table, ProjectionExpression="#s", ExpressionAttributeNames={"#s": "session"}
        ):
            names.extend(item["session"]["S"] for item in page["Items"])
        return names


class SqsInstructionSender:
    """セッションごとの待ち行列に、指示を送る。待ち行列がなければ作る。"""

    def __init__(self, sqs_client, prefix: str) -> None:
        self._client = sqs_client
        self._prefix = prefix

    def send(self, session: str, instruction: Instruction) -> None:
        url = self._client.create_queue(
            QueueName=queue_name(self._prefix, session),
            Attributes={"FifoQueue": "true"},
            tags={TAG_SESSION: session},
        )["QueueUrl"]
        self._client.send_message(
            QueueUrl=url,
            MessageBody=json.dumps(
                {"seq": instruction.seq, "event_id": instruction.event_id, "text": instruction.text},
                ensure_ascii=False,
            ),
            MessageGroupId=session,
            MessageDeduplicationId=_dedup_id(instruction.event_id),
        )

    def drop(self, session: str) -> None:
        try:
            url = self._client.get_queue_url(QueueName=queue_name(self._prefix, session))["QueueUrl"]
            self._client.delete_queue(QueueUrl=url)
        except self._client.exceptions.QueueDoesNotExist:
            pass


class Ec2Compute:
    """Agent Box を、起動テンプレートから作る。

    セッションの名前は、EC2 の目印で渡す。Agent Box は、自分の目印から名前を読む。
    定型も、目印で渡す。読むのはプロキシで、Agent Box は、この目印を書き換えられない。
    """

    def __init__(self, ec2_client, launch_template_id: str) -> None:
        self._client = ec2_client
        self._launch_template_id = launch_template_id

    def describe(self, session: str) -> BoxState:
        instance = self._find(session)
        if instance is None:
            return BoxState()
        tags = {tag["Key"]: tag["Value"] for tag in instance.get("Tags", [])}
        status = {
            "pending": BoxStatus.STARTING,
            "running": BoxStatus.RUNNING,
            "stopping": BoxStatus.STOPPING,
            "stopped": BoxStatus.STOPPED,
            "shutting-down": BoxStatus.TERMINATING,
        }[instance["State"]["Name"]]
        return BoxState(status, int(tags.get(TAG_RECV, "0")), tags.get(TAG_BUSY) == "true")

    def create(self, session: str, preset: str, first_id: str) -> None:
        tags = [{"Key": TAG_SESSION, "Value": session}, {"Key": "Name", "Value": f"agentbox-{session}"}]
        if check_preset(preset):
            tags.append({"Key": TAG_PRESET, "Value": preset})
        self._client.run_instances(
            LaunchTemplate={"LaunchTemplateId": self._launch_template_id},
            MinCount=1,
            MaxCount=1,
            ClientToken=_client_token(check_session(session), first_id),
            TagSpecifications=[
                {"ResourceType": "instance", "Tags": tags},
                {"ResourceType": "volume", "Tags": tags},
            ],
        )

    def start(self, session: str) -> None:
        instance = self._find(session)
        if instance is not None:
            self._client.start_instances(InstanceIds=[instance["InstanceId"]])

    def terminate(self, session: str) -> None:
        instance = self._find(session)
        if instance is not None:
            self._client.terminate_instances(InstanceIds=[instance["InstanceId"]])

    def _find(self, session: str):
        states = ["pending", "running", "stopping", "stopped", "shutting-down"]
        response = self._client.describe_instances(
            Filters=[
                {"Name": f"tag:{TAG_SESSION}", "Values": [session]},
                {"Name": "instance-state-name", "Values": states},
            ]
        )
        instances = [i for r in response["Reservations"] for i in r["Instances"]]
        return instances[0] if instances else None


# --- エージェントが使うもの ---


class SqsInstructionReceiver:
    def __init__(self, sqs_client, queue_url: str, wait_seconds: int = 1) -> None:
        self._client = sqs_client
        self._url = queue_url
        self._wait_seconds = wait_seconds

    def receive(self) -> list[Received]:
        response = self._client.receive_message(
            QueueUrl=self._url,
            MaxNumberOfMessages=10,
            WaitTimeSeconds=self._wait_seconds,
            VisibilityTimeout=30,
        )
        received = []
        for message in response.get("Messages", []):
            item = json.loads(message["Body"])
            received.append(
                Received(
                    Instruction(int(item["seq"]), item["event_id"], item["text"]),
                    message["ReceiptHandle"],
                )
            )
        return received

    def delete(self, receipt: str) -> None:
        self._client.delete_message(QueueUrl=self._url, ReceiptHandle=receipt)


class SqsOutbox:
    def __init__(self, sqs_client, queue_url: str, session: str) -> None:
        self._client = sqs_client
        self._url = queue_url
        self._session = session

    def post(self, completion: Completion) -> None:
        answer = completion.answer
        encoded = answer.encode("utf-8")
        if len(encoded) > _MAX_ANSWER_BYTES:
            answer = encoded[:_MAX_ANSWER_BYTES].decode("utf-8", errors="ignore") + "\n[truncated]"
        seqs = list(completion.seqs)
        body = {"session": self._session, "seqs": seqs, "answer": answer, "is_error": completion.is_error}
        if completion.usage:
            body["usage"] = dict(completion.usage)
        self._client.send_message(
            QueueUrl=self._url,
            MessageBody=json.dumps(body, ensure_ascii=False),
            MessageGroupId=self._session,
            MessageDeduplicationId=_dedup_id(f"{self._session}-{'-'.join(map(str, seqs))}"),
        )


class Ec2Self:
    """自分のEC2に状態の目印を付け、自分を停止する。"""

    def __init__(self, ec2_client, instance_id: str) -> None:
        self._client = ec2_client
        self._instance_id = instance_id

    def publish(self, recv: int, busy: bool) -> None:
        self._client.create_tags(
            Resources=[self._instance_id],
            Tags=[
                {"Key": TAG_RECV, "Value": str(recv)},
                {"Key": TAG_BUSY, "Value": "true" if busy else "false"},
            ],
        )

    def stop_self(self) -> None:
        self._client.stop_instances(InstanceIds=[self._instance_id])


def _client_token(session: str, first_id: str) -> str:
    """同じセッションで2台作らないための値。

    EC2 は、終了した後も、同じ値での作成を前の作成の繰り返しとして扱う。
    同じ名前で作り直したセッションでは、値を変える。
    """
    return "agentbox-" + hashlib.sha256(f"{session}:{first_id}".encode()).hexdigest()[:40]


def _dedup_id(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", value)[:128]


# --- インスタンスの情報 ---

_IMDS = "http://169.254.169.254/latest"
_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # プロキシを通さない


def imds(path: str) -> str:
    token_request = urllib.request.Request(
        f"{_IMDS}/api/token", method="PUT", headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"}
    )
    token = _direct.open(token_request, timeout=5).read().decode()
    request = urllib.request.Request(f"{_IMDS}/{path}", headers={"X-aws-ec2-metadata-token": token})
    return _direct.open(request, timeout=5).read().decode()
