"""手元から指示を入れ、答えを受け取るコマンド。

  python3 -m agentbox.cli send "指示の文章"              新しいセッションを始める
  python3 -m agentbox.cli send -p <定型> "指示の文章"    定型を指定して、新しいセッションを始める
  python3 -m agentbox.cli send -s <セッション> "指示"    既存のセッションに指示する
  python3 -m agentbox.cli watch                          答えを待って表示する
  python3 -m agentbox.cli delete -s <セッション>         セッションを消す

環境変数:
  AGENTBOX_INBOX_URL   管理の受信箱
  AGENTBOX_OUTBOX_URL  答えの待ち行列
"""

import argparse
import json
import os
import sys
import uuid

import boto3

from .aws import check_preset, check_session, encode_inbox_event
from .ports import EventKind, InboxEvent


def send(session: str | None, text: str, preset: str = "") -> str:
    """指示を入れる。定型が効くのは、セッションの最初の指示だけ。"""
    session = check_session(session or uuid.uuid4().hex[:12])
    event_id = str(uuid.uuid4())
    boto3.client("sqs").send_message(
        QueueUrl=os.environ["AGENTBOX_INBOX_URL"],
        MessageBody=encode_inbox_event(InboxEvent(EventKind.INSTRUCTION, session, event_id, text, check_preset(preset))
        ),
        MessageGroupId=session,
        MessageDeduplicationId=event_id,
    )
    return session


def delete(session: str) -> None:
    """セッションの削除を頼む。Agent Box、待ち行列、管理の記録が、数分のうちに消える。"""
    boto3.client("sqs").send_message(
        QueueUrl=os.environ["AGENTBOX_INBOX_URL"],
        MessageBody=encode_inbox_event(InboxEvent(EventKind.DELETE, check_session(session))),
        MessageGroupId=session,
        MessageDeduplicationId=str(uuid.uuid4()),
    )


def watch(once: bool) -> None:
    sqs = boto3.client("sqs")
    url = os.environ["AGENTBOX_OUTBOX_URL"]
    while True:
        response = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=20)
        for message in response.get("Messages", []):
            item = json.loads(message["Body"])
            mark = " (error)" if item.get("is_error") else ""
            print(f"--- {item['session']} #{','.join(map(str, item['seqs']))}{mark}")
            print(item["answer"], flush=True)
            if item.get("usage"):
                print("usage: " + json.dumps(item["usage"]), flush=True)
            sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
            if once:
                return


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agentbox")
    commands = parser.add_subparsers(dest="command", required=True)
    send_parser = commands.add_parser("send")
    send_parser.add_argument("-s", "--session")
    send_parser.add_argument("-p", "--preset", default="")
    send_parser.add_argument("text")
    watch_parser = commands.add_parser("watch")
    watch_parser.add_argument("--once", action="store_true")
    delete_parser = commands.add_parser("delete")
    delete_parser.add_argument("-s", "--session", required=True)
    options = parser.parse_args(argv)

    if options.command == "send":
        print(send(options.session, options.text, options.preset))
    elif options.command == "delete":
        delete(options.session)
    else:
        watch(options.once)
    return 0


if __name__ == "__main__":
    sys.exit(main())
