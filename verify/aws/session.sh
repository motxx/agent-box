#!/usr/bin/env bash
# 段階1の完了条件を確かめる。指示を入れると答えが届くこと、操作をやめると停止すること、
# 指示で再開すること。
#
# 使い方:
#   AWS_PROFILE=<名前> bash verify/aws/session.sh new "指示"   # 新しいセッションを始めて、答えを待つ
#   AGENTBOX_PRESET=<定型> ... session.sh new "指示"           # 定型を指定して始める (省くと、既定の定型)
#   AWS_PROFILE=<名前> bash verify/aws/session.sh say "指示"   # 同じセッションに指示して、答えを待つ
#   AWS_PROFILE=<名前> bash verify/aws/session.sh status       # いまの状態を表示する
#
# 先に infra.sh --apply を済ませておく。答えは、最長で20分待つ。
# 結果は verify/aws/out/session-<時刻>.txt に残る (.gitignore の対象)。
set -euo pipefail

command=${1:?new、say、status のどれかを指定してください}
text=${2:-}
root=$(cd "$(dirname "$0")/../.." && pwd)
out="$root/verify/aws/out"
mkdir -p "$out"
exec > >(tee "$out/session-$(date -u +%H%M%S)-$command.txt") 2>&1

[ -f "$out/cli_env" ] || { echo "先に infra.sh --apply を実行してください" >&2; exit 1; }
# shellcheck disable=SC1091
. "$out/cli_env"
export AWS_PAGER=""
name=${AGENTBOX_NAME:-agentbox}

status() {
  echo
  echo "## EC2"
  aws ec2 describe-instances \
    --filters "Name=tag:agentbox:stack,Values=$name" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[].Instances[].{Id:InstanceId,Name:Tags[?Key==`Name`]|[0].Value,State:State.Name,Recv:Tags[?Key==`agentbox:recv`]|[0].Value,Busy:Tags[?Key==`agentbox:busy`]|[0].Value,Launched:LaunchTime}' \
    --output table || true
  aws ec2 describe-instances \
    --filters "Name=tag-key,Values=agentbox:session" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[].Instances[].{Id:InstanceId,Session:Tags[?Key==`agentbox:session`]|[0].Value,State:State.Name,Recv:Tags[?Key==`agentbox:recv`]|[0].Value,Busy:Tags[?Key==`agentbox:busy`]|[0].Value,Reason:StateTransitionReason}' \
    --output table || true
  echo
  echo "## 待ち行列 (たまっている件数、処理中の件数)"
  for url in $(aws sqs list-queues --queue-name-prefix "$name" --query 'QueueUrls' --output text); do
    counts=$(aws sqs get-queue-attributes --queue-url "$url" \
      --attribute-names ApproximateNumberOfMessages ApproximateNumberOfMessagesNotVisible \
      --query 'Attributes.[ApproximateNumberOfMessages,ApproximateNumberOfMessagesNotVisible]' --output text)
    echo "${url##*/}: $counts"
  done
  echo
  echo "## 管理の記録"
  aws dynamodb scan --table-name "$name-sessions" --query 'Items' --output json || true
}

details() {
  echo
  echo "## 管理の関数の記録 (直近30分)"
  aws logs tail "/aws/lambda/$name-control" --since 30m --format short 2>&1 | grep -v -E 'START|END|REPORT|INIT_START' | tail -n 40 || true
  for id in $(aws ec2 describe-instances \
    --filters "Name=tag:agentbox:stack,Values=$name" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
    --query 'Reservations[].Instances[].InstanceId' --output text) \
    $(aws ec2 describe-instances --filters "Name=tag-key,Values=agentbox:session" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
      --query 'Reservations[].Instances[].InstanceId' --output text); do
    echo
    echo "## 起動の記録の末尾: $id"
    aws ec2 get-console-output --instance-id "$id" --latest --query Output --output text 2>&1 | tail -n 40 || true
  done
}

echo "# セッションの確認 ($command) $(date -u +%Y-%m-%dT%H:%M:%SZ)"

if [ "$command" = status ]; then
  status
  details
  echo
  echo "# 終わり"
  exit 0
fi

case "$command" in new | say) ;; *) echo "new、say、status のどれかを指定してください" >&2; exit 2 ;; esac
[ -n "$text" ] || { echo "指示の文章を指定してください" >&2; exit 2; }

# 手元のコマンドには boto3 が要る。なければ、出力用のディレクトリに専用の環境を作る。
python=python3
if ! python3 -c 'import boto3' 2>/dev/null; then
  [ -x "$out/venv/bin/python" ] || python3 -m venv "$out/venv"
  "$out/venv/bin/python" -c 'import boto3' 2>/dev/null || "$out/venv/bin/pip" install --quiet boto3
  python="$out/venv/bin/python"
fi

cd "$root"

# 前の実行で受け取りそこねた答えが残っていると、今回の答えと取り違える。先に受け取っておく。
if [ "$command" = say ] && [ -f "$out/session" ]; then
  AGENTBOX_WATCH_SESSION=$(cat "$out/session") "$python" - <<'PY'
import json, os
import boto3

session = os.environ["AGENTBOX_WATCH_SESSION"]
url = os.environ["AGENTBOX_OUTBOX_URL"]
sqs = boto3.client("sqs")
while True:
    messages = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=1).get("Messages", [])
    mine = [m for m in messages if json.loads(m["Body"]).get("session") == session]
    if not mine:
        break
    for message in mine:
        item = json.loads(message["Body"])
        print(f"残っていた答え #{','.join(map(str, item['seqs']))}: {item['answer']}")
        sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
PY
fi

if [ "$command" = new ]; then
  session=$("$python" -m agentbox.cli send ${AGENTBOX_PRESET:+-p "$AGENTBOX_PRESET"} "$text")
  [ -z "${AGENTBOX_PRESET:-}" ] || echo "定型: $AGENTBOX_PRESET"
  echo "$session" > "$out/session"
else
  [ -f "$out/session" ] || { echo "先に new でセッションを始めてください" >&2; exit 1; }
  session=$(cat "$out/session")
  "$python" -m agentbox.cli send -s "$session" "$text" >/dev/null
fi
echo "セッション: $session"
echo "指示: $text"
echo "送信: $(date -u +%H:%M:%S)"

echo
echo "## 答えを待つ"
code=0
AGENTBOX_WATCH_SESSION=$session "$python" - <<'PY' || code=$?
import json, os, sys, time
import boto3

session = os.environ["AGENTBOX_WATCH_SESSION"]
url = os.environ["AGENTBOX_OUTBOX_URL"]
sqs, ec2 = boto3.client("sqs"), boto3.client("ec2")
start = time.time()
last = None
while time.time() - start < 1200:
    found = ec2.describe_instances(Filters=[{"Name": "tag:agentbox:session", "Values": [session]}])
    states = [
        (i["InstanceId"], i["State"]["Name"], {t["Key"]: t["Value"] for t in i.get("Tags", [])})
        for r in found["Reservations"] for i in r["Instances"] if i["State"]["Name"] != "terminated"
    ]
    now = [(i, s, t.get("agentbox:recv"), t.get("agentbox:busy")) for i, s, t in states]
    if now != last:
        print(f"{int(time.time() - start):4d}秒  EC2: {now or 'まだない'}", flush=True)
        last = now
    response = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=10)
    for message in response.get("Messages", []):
        item = json.loads(message["Body"])
        if item.get("session") != session:
            continue  # ほかのセッションの答えは、消さずに残す
        mark = " (エラー)" if item.get("is_error") else ""
        print(f"{int(time.time() - start):4d}秒  答え #{','.join(map(str, item['seqs']))}{mark}:")
        print(item["answer"], flush=True)
        if item.get("usage"):
            print("使用量: " + json.dumps(item["usage"]), flush=True)
        sqs.delete_message(QueueUrl=url, ReceiptHandle=message["ReceiptHandle"])
        sys.exit(0)
print("20分待ちましたが、答えは届きませんでした")
sys.exit(3)
PY

status
[ "$code" = 0 ] || details
echo
echo "# 終わり"
exit "$code"
