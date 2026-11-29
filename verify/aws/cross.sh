#!/usr/bin/env bash
# ほかのアカウントのロールを、Agent Box と同じ条件で使えることを確かめる。
# 開発環境は読み書きでき、本番環境は読めるが書けず、定型にないロールは使えないことを見る。
#
# Agent Box と同じ区画、同じ通信の規則で、ロールを持たない確認用の EC2 を動かす。
# 定型を変えて、2回動かす (既定の定型と、readonly)。エージェントには頼まない。
#
# 使い方:
#   AWS_PROFILE=<名前> bash verify/aws/cross.sh          # 作るものを表示するだけ
#   AWS_PROFILE=<名前> bash verify/aws/cross.sh --apply  # 確認用の EC2 を動かす
#
# 先に、demo.sh --apply と、その後の infra.sh --apply を済ませておく。
# 開発環境には、小さなファイル、12MB のファイル、ログの1行、メトリクスの1点、表の1件を書き込む。
# 結果は verify/aws/out/cross.txt に残る (.gitignore の対象)。
set -euo pipefail

apply=${1:-}
case "$apply" in "" | --apply) ;; *) echo "引数は --apply だけです" >&2; exit 2 ;; esac
here=$(cd "$(dirname "$0")" && pwd)
out="$here/out"
mkdir -p "$out"
exec > >(tee "$out/cross.txt") 2>&1

[ -f "$out/cli_env" ] || { echo "先に infra.sh --apply を実行してください" >&2; exit 1; }
[ -f "$out/demo.json" ] || { echo "先に demo.sh --apply を実行してください" >&2; exit 1; }
# shellcheck disable=SC1091
. "$out/cli_env"
outbox=$AGENTBOX_OUTBOX_URL
region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
export AWS_REGION=$region AWS_PAGER=""
name=${AGENTBOX_NAME:-agentbox}
field() { jq -r "$1" "$out/demo.json"; }

echo "# ほかのアカウントのロールの確認 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
proxy_ip=$(aws ec2 describe-instances \
  --filters "Name=tag:Name,Values=$name-proxy" "Name=instance-state-name,Values=running" \
  --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text)
[ "$proxy_ip" != None ] || { echo "プロキシが動いていません。先に起動してください" >&2; exit 1; }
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

echo "プロキシ: $proxy_ip"
echo "開発環境: アカウント $(field .dev.account)  バケット $(field .dev.bucket)"
echo "本番環境: アカウント $(field .prod.account)  バケット $(field .prod.bucket)"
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
id=""
cleanup() {
  rm -f "$userdata"
  [ -z "$id" ] || aws ec2 terminate-instances --instance-ids "$id" \
    --query 'TerminatingInstances[0].CurrentState.Name' --output text || true
}
trap cleanup EXIT

# 確認用の EC2 の中で動かすもの。前半は、Agent Box の起動時の準備と同じこと。
prepare() {
  sed -e "s/@REGION@/$region/g" -e "s/@PROXY_IP@/$proxy_ip/g" -e "s|@OUTBOX@|$outbox|g" \
    -e "s|@DEV_BUCKET@|$(field .dev.bucket)|g" -e "s|@PROD_BUCKET@|$(field .prod.bucket)|g" \
    -e "s|@DEV_LOGS@|$(field .dev.log_group)|g" -e "s|@PROD_LOGS@|$(field .prod.log_group)|g" \
    -e "s|@DEV_NS@|$(field .dev.namespace)|g" -e "s|@PROD_NS@|$(field .prod.namespace)|g" \
    -e "s|@DEV_TABLE@|$(field .dev.table)|g" \
    -e "s|@DEV_CLUSTER@|$(field .dev.cluster)|g" -e "s|@PROD_CLUSTER@|$(field .prod.cluster)|g" \
    -e "s/@CASE@/$1/g" > "$userdata" <<'SCRIPT'
#!/bin/bash
token=$(curl -s -m 5 -X PUT http://169.254.169.254/latest/api/token -H 'X-aws-ec2-metadata-token-ttl-seconds: 300')
self=$(curl -s -m 5 -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/instance-id)
export AWS_DEFAULT_REGION=@REGION@ AWS_PAGER="" HOME=/root
proxy=http://@PROXY_IP@:8080
t() { echo "### $1"; shift; "$@" 2>&1 | tail -n 4 | cut -c1-300; echo "exit=${PIPESTATUS[0]}"; }

# プロキシの証明書と、このセッションで使えるロールの別名を受け取る。
for attempt in 1 2 3 4 5 6; do
  curl -s -m 15 -x "$proxy" -o /root/proxy-ca.pem http://ca.agentbox.internal/ca.pem
  curl -s -m 15 -x "$proxy" -o /root/profiles.json http://ca.agentbox.internal/aws-profiles
  grep -q '"profiles"' /root/profiles.json 2>/dev/null && break
  sleep 5
done
cat /etc/pki/tls/certs/ca-bundle.crt /root/proxy-ca.pem > /root/ca-bundle.pem
python3 - <<'PY'
import json
names = json.load(open("/root/profiles.json")).get("profiles", []) + ["dev", "prod", "admin"]
with open("/root/aws-config", "w") as f:
    for name in dict.fromkeys(names):
        f.write(f"[profile {name}]\nregion = @REGION@\naws_access_key_id = agentbox-{name}\n"
                "aws_secret_access_key = agent-box-placeholder\n\n")
PY
export HTTPS_PROXY=$proxy NO_PROXY=169.254.169.254 AWS_CA_BUNDLE=/root/ca-bundle.pem
export AWS_ACCESS_KEY_ID=agent-box-placeholder AWS_SECRET_ACCESS_KEY=agent-box-placeholder
export AWS_CONFIG_FILE=/root/aws-config
echo "written by cross.sh from $self" > /root/small.txt
dd if=/dev/urandom of=/root/large.bin bs=1M count=12 status=none

roundtrip() {
  aws --profile dev s3 cp --no-progress /root/large.bin "s3://@DEV_BUCKET@/cross-test/large.bin" >/dev/null \
    && aws --profile dev s3 cp --no-progress "s3://@DEV_BUCKET@/cross-test/large.bin" /root/back.bin >/dev/null \
    && cmp /root/large.bin /root/back.bin && echo identical
}
presigned() {
  url=$(aws --profile dev s3 presign "s3://@DEV_BUCKET@/hello.txt")
  curl -sS -m 15 --cacert /root/ca-bundle.pem -x "$proxy" -o /dev/null -w '%{http_code}\n' "$url"
}
default_case() {
  t 01-profiles cat /root/profiles.json
  t 02-dev-s3-read aws --profile dev s3 cp --no-progress "s3://@DEV_BUCKET@/hello.txt" -
  t 03-dev-s3-write aws --profile dev s3 cp --no-progress /root/small.txt "s3://@DEV_BUCKET@/cross-test/small.txt"
  t 04-dev-s3-large-roundtrip roundtrip
  t 05-dev-s3-delete aws --profile dev s3 rm "s3://@DEV_BUCKET@/cross-test/large.bin"
  t 06-dev-logs-write-stream aws --profile dev logs create-log-stream --log-group-name "@DEV_LOGS@" --log-stream-name "cross-$self"
  t 07-dev-logs-write aws --profile dev logs put-log-events --log-group-name "@DEV_LOGS@" --log-stream-name "cross-$self" \
    --log-events "timestamp=$(($(date +%s) * 1000)),message=written by cross.sh" --query 'rejectedLogEventsInfo'
  t 08-dev-logs-read aws --profile dev logs filter-log-events --log-group-name "@DEV_LOGS@" --filter-pattern ERROR \
    --max-items 3 --query 'events[].message' --output text
  t 09-dev-metric-write aws --profile dev cloudwatch put-metric-data --namespace "@DEV_NS@" --metric-name CrossTest --value 1
  t 10-dev-ecs-read aws --profile dev ecs describe-clusters --clusters "@DEV_CLUSTER@" --query 'clusters[].[clusterName,status]' --output text
  t 11-dev-ecr-read aws --profile dev ecr describe-repositories --query 'repositories[].repositoryName' --output text
  t 12-prod-s3-read aws --profile prod s3 cp --no-progress "s3://@PROD_BUCKET@/hello.txt" -
  t 13-prod-s3-list aws --profile prod s3 ls "s3://@PROD_BUCKET@/"
  t 14-prod-logs-read aws --profile prod logs filter-log-events --log-group-name "@PROD_LOGS@" --filter-pattern ERROR \
    --max-items 3 --query 'events[].message' --output text
  t 15-prod-metrics-read aws --profile prod cloudwatch list-metrics --namespace "@PROD_NS@" --query 'Metrics[].MetricName' --output text
  t 16-prod-ecs-read aws --profile prod ecs describe-clusters --clusters "@PROD_CLUSTER@" --query 'clusters[].[clusterName,status]' --output text
  t 17-prod-ecr-read aws --profile prod ecr describe-repositories --query 'repositories[].repositoryName' --output text
  t 18-prod-s3-write aws --profile prod s3 cp --no-progress /root/small.txt "s3://@PROD_BUCKET@/cross-test/small.txt"
  t 19-prod-s3-delete aws --profile prod s3 rm "s3://@PROD_BUCKET@/hello.txt"
  t 20-prod-logs-write aws --profile prod logs create-log-stream --log-group-name "@PROD_LOGS@" --log-stream-name "cross-$self"
  t 21-prod-metric-write aws --profile prod cloudwatch put-metric-data --namespace "@PROD_NS@" --metric-name CrossTest --value 1
  t 22-prod-ecr-login aws --profile prod ecr get-authorization-token --query 'authorizationData[0].expiresAt'
  t 23-dev-role-on-prod-bucket aws --profile dev s3 ls "s3://@PROD_BUCKET@/"
  t 24-dev-list-all-buckets aws --profile dev s3api list-buckets
  t 25-no-profile aws logs describe-log-groups --limit 1
  t 26-unknown-role aws --profile admin logs describe-log-groups --limit 1
  t 27-box-role-by-name env AWS_ACCESS_KEY_ID=agentbox-box aws logs describe-log-groups --limit 1
  t 28-url-signed-request presigned
  t 29-dev-extra-service-write aws --profile dev dynamodb put-item --table-name "@DEV_TABLE@" \
    --item '{"id":{"S":"cross-test"},"note":{"S":"written by cross.sh"}}'
  t 30-dev-extra-service-read aws --profile dev dynamodb get-item --table-name "@DEV_TABLE@" \
    --key '{"id":{"S":"cross-test"}}' --query 'Item.note.S' --output text
  t 31-prod-extra-service aws --profile prod dynamodb describe-table --table-name "@DEV_TABLE@"
}
readonly_case() {
  t 51-profiles cat /root/profiles.json
  t 52-prod-s3-read aws --profile prod s3 cp --no-progress "s3://@PROD_BUCKET@/hello.txt" -
  t 53-prod-logs-read aws --profile prod logs filter-log-events --log-group-name "@PROD_LOGS@" --filter-pattern ERROR \
    --max-items 3 --query 'events[].message' --output text
  t 54-dev-s3-read aws --profile dev s3 cp --no-progress "s3://@DEV_BUCKET@/hello.txt" -
  t 55-dev-logs-read aws --profile dev logs describe-log-groups --limit 1
}
@CASE@_case 2>&1 | tr -cd '\11\12\40-\176' > /root/result.txt
{ echo "@@@ agentbox-cross-test begin"; cat /root/result.txt; echo "@@@ agentbox-cross-test end"; } > /dev/console 2>&1
# 結果を、Agent Box と同じ経路で送る。
aws sqs send-message --queue-url '@OUTBOX@' --message-body file:///root/result.txt \
  --message-group-id cross-test --message-deduplication-id "$self" > /dev/console 2>&1
sleep 30
shutdown -h now
SCRIPT
}

run_case() {
  local case_name=$1 preset=$2 tags
  echo
  echo "## 確認用の EC2 を動かす (定型: ${preset:-既定})"
  prepare "$case_name"
  tags="{Key=Name,Value=$name-cross-test},{Key=agentbox:session,Value=crosstest}"
  [ -z "$preset" ] || tags="$tags,{Key=agentbox:preset,Value=$preset}"
  id=$(aws ec2 run-instances --image-id "$ami" --instance-type t3.micro \
    --subnet-id "$subnet" --security-group-ids "$group" --no-associate-public-ip-address \
    --metadata-options "HttpTokens=required,HttpPutResponseHopLimit=1" \
    --instance-initiated-shutdown-behavior terminate \
    --user-data "file://$userdata" \
    --tag-specifications "ResourceType=instance,Tags=[$tags]" \
    --query 'Instances[0].InstanceId' --output text)
  echo "確認用の EC2: $id"

  local result="" log="" messages handle state
  for n in $(seq 40); do
    messages=$(aws sqs receive-message --queue-url "$outbox" --max-number-of-messages 10 --wait-time-seconds 10 \
      --visibility-timeout 5 --attribute-names MessageGroupId --output json || echo '{}')
    handle=$(jq -r '[.Messages[]? | select(.Attributes.MessageGroupId == "cross-test")][0].ReceiptHandle // empty' <<<"$messages")
    if [ -n "$handle" ]; then
      result=$(jq -r '[.Messages[]? | select(.Attributes.MessageGroupId == "cross-test")][0].Body' <<<"$messages")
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
  echo "## 結果 (定型: ${preset:-既定})"
  if [ -n "$result" ]; then
    echo "$result"
  else
    echo "結果を受け取れませんでした。起動の記録の末尾:"
    echo "$log" | tail -n 40
  fi

  aws ec2 terminate-instances --instance-ids "$id" --query 'TerminatingInstances[0].CurrentState.Name' --output text
  aws ec2 wait instance-terminated --instance-ids "$id"
  id=""
}

run_case default ""
run_case readonly readonly

cat <<'GUIDE'

## 結果の見方 (想定どおりの場合)
既定の定型 (開発環境と本番環境のロールを使える)
01         "profiles": ["dev", "prod"]
02〜11     成功 (exit=0)。開発環境は、読み書きできる。04 は identical
12〜17     成功 (exit=0)。本番環境は、読める
18〜22     AccessDenied。本番環境には、書けない。ECR の認証用のトークンも取れない
23 24      プロキシが拒否する (ロールに許したバケットのほかは、通さない)
25 26 27   プロキシが拒否する (プロファイルなし、知らないロール、Agent Box 自身のロール)
28         403 (URL に署名を埋め込んだ要求は、通さない)
29 30      成功 (exit=0)。足したサービス (DynamoDB) を、開発環境のロールで使える
31         プロキシが拒否する (足したサービスは、services に書いたロールでしか使えない)

定型 readonly (本番環境のロールだけを使える)
51         "profiles": ["prod"]
52 53      成功 (exit=0)
54 55      プロキシが拒否する (role dev is not available in this session)
GUIDE
echo
echo "# 終わり"
