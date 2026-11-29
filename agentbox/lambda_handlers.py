"""管理と見回りの関数。AWS Lambda から呼ばれます。

環境変数:
  AGENTBOX_SESSIONS_TABLE      管理の記録の表
  AGENTBOX_INBOX_URL           管理の受信箱
  AGENTBOX_QUEUE_PREFIX        セッションごとの待ち行列の名前の先頭
  AGENTBOX_LAUNCH_TEMPLATE_ID  Agent Box の起動テンプレート
"""

import json
import os
import time

import boto3

from . import control
from .aws import (
    DynamoSessionStore,
    Ec2Compute,
    SqsInstructionSender,
    decode_inbox_event,
    encode_inbox_event,
)
from .ports import EventKind, InboxEvent


def control_handler(event, context):
    """受信箱の件を、届いた順に処理する。

    失敗した件と、その後ろの件を、失敗として返す。受信箱は、同じセッションの件を
    順番どおりにもう一度届ける。
    """
    store = DynamoSessionStore(boto3.client("dynamodb"), os.environ["AGENTBOX_SESSIONS_TABLE"])
    sender = SqsInstructionSender(boto3.client("sqs"), os.environ["AGENTBOX_QUEUE_PREFIX"])
    compute = Ec2Compute(boto3.client("ec2"), os.environ["AGENTBOX_LAUNCH_TEMPLATE_ID"])

    records = event["Records"]
    failures = []
    for index, record in enumerate(records):
        try:
            control.handle(decode_inbox_event(record["body"]), store, sender, compute)
        except Exception as error:  # 1件の失敗で、関数全体を落とさない
            level = "info" if isinstance(error, control.Deferred) else "error"
            print(json.dumps({"level": level, "message_id": record["messageId"], "error": repr(error)}))
            failures = [{"itemIdentifier": r["messageId"]} for r in records[index:]]
            break
    return {"batchItemFailures": failures}


def patrol_handler(event, context):
    """すべてのセッションについて、見回りの件を受信箱に入れる。"""
    store = DynamoSessionStore(boto3.client("dynamodb"), os.environ["AGENTBOX_SESSIONS_TABLE"])
    sqs = boto3.client("sqs")
    minute = int(time.time() // 60)
    sessions = store.sessions()
    for session in sessions:
        sqs.send_message(
            QueueUrl=os.environ["AGENTBOX_INBOX_URL"],
            MessageBody=encode_inbox_event(InboxEvent(EventKind.TICK, session)),
            MessageGroupId=session,
            MessageDeduplicationId=f"tick-{session}-{minute}",
        )
    return {"sessions": len(sessions)}
