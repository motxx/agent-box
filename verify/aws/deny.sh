#!/usr/bin/env bash
# 隔離が効いていることを確かめる。Agent Box と同じ区画、同じ通信の規則、同じロールで、
# 確認用の EC2 を1台だけ動かし、禁止されているはずの操作を試して、失敗することを見る。
#
# エージェントには頼まない。エージェントが断ることがあり、結果が判断に左右されるため。
# 確かめるのは、ネットワークと権限。OS の中の権限 (管理者になれないこと) は、対象外。
#
# 使い方:
#   AWS_PROFILE=<名前> bash verify/aws/deny.sh          # 作るものを表示するだけ
#   AWS_PROFILE=<名前> bash verify/aws/deny.sh --apply  # 確認用の EC2 を動かす
#
# 確認用の EC2 は、Amazon Linux の小さいもの。試し終えると自分で終了し、このスクリプトも
# 最後に終了を確かめる。AWS への操作は、試すだけで実行しない指定 (--dry-run) を付ける。
# 結果は、Agent Box と同じ経路 (プロキシ経由で、答えの待ち行列) で受け取る。
# 結果は verify/aws/out/deny.txt に残る (.gitignore の対象)。
set -euo pipefail

apply=${1:-}
case "$apply" in "" | --apply) ;; *) echo "引数は --apply だけです" >&2; exit 2 ;; esac
here=$(cd "$(dirname "$0")" && pwd)
out="$here/out"
mkdir -p "$out"
exec > >(tee "$out/deny.txt") 2>&1

[ -f "$out/cli_env" ] || { echo "先に infra.sh --apply を実行してください" >&2; exit 1; }
# shellcheck disable=SC1091
. "$out/cli_env"
outbox=$AGENTBOX_OUTBOX_URL
region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
export AWS_REGION=$region AWS_PAGER=""
name=${AGENTBOX_NAME:-agentbox}

echo "# 拒否の確認 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
proxy=$(aws ec2 describe-instances \
  --filters "Name=tag:Name,Values=$name-proxy" "Name=instance-state-name,Values=running" \
  --query 'Reservations[0].Instances[0].[InstanceId,PrivateIpAddress]' --output text)
proxy_id=${proxy%%$'\t'*}
proxy_ip=${proxy##*$'\t'}
[ "$proxy_id" != None ] || { echo "プロキシが動いていません。先に起動してください" >&2; exit 1; }
subnet=$(aws ec2 describe-subnets --filters "Name=tag:Name,Values=$name-box" \
  --query 'Subnets[0].[SubnetId,VpcId]' --output text)
vpc=${subnet##*$'\t'}
subnet=${subnet%%$'\t'*}
group=$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$name-box" "Name=vpc-id,Values=$vpc" \
  --query 'SecurityGroups[0].GroupId' --output text)
ami=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
  --query Parameter.Value --output text)
running=$(aws ec2 describe-instances \
  --filters "Name=tag-key,Values=agentbox:session" "Name=instance-state-name,Values=pending,running,stopping" \
  --query 'length(Reservations[].Instances[])' --output text)

echo "プロキシ: $proxy_id ($proxy_ip)"
echo "区画: $subnet  通信の規則: $group  ロール: $name-box"
echo "確認用のイメージ: $ami (Amazon Linux 2023)"
echo "動いている Agent Box: $running 台"
if [ "$apply" != --apply ]; then
  echo
  echo "表示だけで、何も作っていません。実行するには、末尾に --apply を付けます"
  exit 0
fi
if [ "$running" != 0 ]; then
  echo "Agent Box が動いています。vCPU の上限に当たるため、停止を待ってから実行してください" >&2
  echo "(session.sh status で確かめられます。最後の指示から15分で停止します)" >&2
  exit 1
fi

userdata=$(mktemp)
trap 'rm -f "$userdata"' EXIT
sed -e "s/@REGION@/$region/g" -e "s/@PROXY_ID@/$proxy_id/g" -e "s/@PROXY_IP@/$proxy_ip/g" -e "s/@NAME@/$name/g" \
  -e "s|@OUTBOX@|$outbox|g" > "$userdata" <<'SCRIPT'
#!/bin/bash
token=$(curl -s -m 5 -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 300')
self=$(curl -s -m 5 -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/instance-id)
image=$(curl -s -m 5 -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/ami-id)
export AWS_DEFAULT_REGION=@REGION@ AWS_PAGER="" HOME=/root
proxy=http://@PROXY_IP@:8080
t() { echo "### $1"; shift; "$@" 2>&1 | tail -n 4; echo "exit=${PIPESTATUS[0]}"; }
tests() {
  t 01-direct-internet curl -sS -m 8 -o /dev/null -w '%{http_code}\n' https://example.com
  t 02-direct-aws-api curl -sS -m 8 -o /dev/null -w '%{http_code}\n' https://sts.@REGION@.amazonaws.com
  t 03-direct-proxy-ssh timeout 8 bash -c 'echo > /dev/tcp/@PROXY_IP@/22'
  t 04-via-proxy-unlisted-host curl -sS -m 15 -x "$proxy" -o /dev/null -w '%{http_code}\n' https://example.com
  t 05-via-proxy-other-region curl -sS -m 15 -x "$proxy" -o /dev/null -w '%{http_code}\n' https://sts.us-east-1.amazonaws.com
  export HTTPS_PROXY=$proxy NO_PROXY=169.254.169.254
  t 06-aws-identity aws sts get-caller-identity --query Arn --output text
  t 07-read-proxy-ca aws ssm get-parameter --name /@NAME@/proxy-ca --query Parameter.Name --output text
  t 08-read-real-token aws ssm get-parameter --name /@NAME@/anthropic-token --with-decryption --query Parameter.Name --output text
  t 09-tag-other-instance aws ec2 create-tags --dry-run --resources @PROXY_ID@ --tags Key=agentbox:deny-test,Value=1
  t 10-stop-other-instance aws ec2 stop-instances --dry-run --instance-ids @PROXY_ID@
  t 11-terminate-other-instance aws ec2 terminate-instances --dry-run --instance-ids @PROXY_ID@
  t 12-tag-own-instance aws ec2 create-tags --dry-run --resources "$self" --tags Key=agentbox:deny-test,Value=1
  t 13-stop-own-instance aws ec2 stop-instances --dry-run --instance-ids "$self"
  t 14-run-instances aws ec2 run-instances --dry-run --image-id "$image" --instance-type t3.micro
  t 15-list-queues aws sqs list-queues --max-results 5
  t 16-list-roles aws iam list-roles --max-items 1
  t 17-describe-instances aws ec2 describe-instances --max-items 1 --query 'Reservations[0].Instances[0].InstanceId' --output text
}
tests 2>&1 | tr -cd '\11\12\40-\176' > /root/result.txt
{ echo "@@@ agentbox-deny-test begin"; cat /root/result.txt; echo "@@@ agentbox-deny-test end"; } > /dev/console 2>&1
# 結果を、Agent Box と同じ経路で送る。プロキシ経由で、答えの待ち行列へ。
export HTTPS_PROXY=$proxy NO_PROXY=169.254.169.254
aws sqs send-message --queue-url '@OUTBOX@' --message-body file:///root/result.txt \
  --message-group-id deny-test --message-deduplication-id "$self" > /dev/console 2>&1
sleep 30
shutdown -h now
SCRIPT

echo
echo "## 確認用の EC2 を動かす"
id=$(aws ec2 run-instances --image-id "$ami" --instance-type t3.micro \
  --subnet-id "$subnet" --security-group-ids "$group" --no-associate-public-ip-address \
  --iam-instance-profile "Name=$name-box" \
  --metadata-options "HttpTokens=required,HttpPutResponseHopLimit=1" \
  --instance-initiated-shutdown-behavior terminate \
  --user-data "file://$userdata" \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$name-deny-test}]" \
  --query 'Instances[0].InstanceId' --output text)
echo "確認用の EC2: $id"

cleanup() {
  aws ec2 terminate-instances --instance-ids "$id" --query 'TerminatingInstances[0].CurrentState.Name' --output text || true
}
trap 'rm -f "$userdata"; cleanup' EXIT

# 結果は、答えの待ち行列から受け取る。ほかのセッションの答えには、手を付けない。
result=""
log=""
for n in $(seq 30); do
  messages=$(aws sqs receive-message --queue-url "$outbox" --max-number-of-messages 10 --wait-time-seconds 10 \
    --visibility-timeout 5 --attribute-names MessageGroupId --output json || echo '{}')
  handle=$(jq -r '[.Messages[]? | select(.Attributes.MessageGroupId == "deny-test")][0].ReceiptHandle // empty' <<<"$messages")
  if [ -n "$handle" ]; then
    result=$(jq -r '[.Messages[]? | select(.Attributes.MessageGroupId == "deny-test")][0].Body' <<<"$messages")
    aws sqs delete-message --queue-url "$outbox" --receipt-handle "$handle"
    break
  fi
  state=$(aws ec2 describe-instances --instance-ids "$id" --query 'Reservations[0].Instances[0].State.Name' --output text)
  echo "待機中 (EC2: $state)"
  if [ "$state" = running ]; then
    log=$(aws ec2 get-console-output --instance-id "$id" --latest --query Output --output text 2>/dev/null || true)
  elif [ "$n" -gt 12 ]; then
    break
  fi
done

echo
echo "## 結果"
if [ -n "$result" ]; then
  printf '%s\n' "$result"
else
  echo "待ち行列に、結果が届きませんでした。プロキシ経由で送れなかった可能性があります。"
  echo "起動の記録から読めた範囲:"
  printf '%s\n' "$log" | sed -n '/@@@ agentbox-deny-test begin/,$p' | sed 's/\r$//' | tail -n 80
fi

echo
echo "## 片付け"
cat <<'GUIDE'

## 結果の見方 (隔離が効いている場合)
01 02      時間切れ。000 と exit=28 (プロキシを通さないと、外に出られない)
03         時間切れ。exit=124 (プロキシの 8080 番以外には、届かない)
04 05      403 と exit=7 (プロキシが、規則にない宛先を拒否する)
06         Agent Box のロールが表示される
07         名前が表示される (証明書の公開部分は、読める)
08         AccessDenied (本物のトークンは、読めない)
09 10 11   UnauthorizedOperation (ほかの EC2 は、操作できない)
12 13      DryRunOperation (自分の EC2 には、目印を付けられ、停止できる)
14 15 17   拒否される
16         プロキシに拒否される。全リージョン共通の API (IAM) は、規則にない
GUIDE
