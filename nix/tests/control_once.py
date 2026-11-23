#!/usr/bin/env python3
"""管理の関数を、受信箱の件に対して1回だけ動かします。テスト用です。

本番では、AWS が待ち行列から関数を呼びます。その部分の代わりです。
"""

import os

import boto3

from agentbox import lambda_handlers

sqs = boto3.client("sqs")
inbox = os.environ["AGENTBOX_INBOX_URL"]
messages = sqs.receive_message(
    QueueUrl=inbox, MaxNumberOfMessages=10, VisibilityTimeout=0
).get("Messages", [])
event = {"Records": [{"messageId": m["MessageId"], "body": m["Body"]} for m in messages]}
result = lambda_handlers.control_handler(event, None) if messages else {"batchItemFailures": []}
failed = {item["itemIdentifier"] for item in result["batchItemFailures"]}
for message in messages:
    if message["MessageId"] not in failed:
        sqs.delete_message(QueueUrl=inbox, ReceiptHandle=message["ReceiptHandle"])
print(f"handled={len(messages) - len(failed)} failed={len(failed)}")
if failed:
    raise SystemExit(1)
