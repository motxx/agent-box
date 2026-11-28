#!/usr/bin/env bash
# 署名の付け直しを、実際の AWS に向けて確かめる。
#
# 手元でプロキシを動かし、本物の認証情報 (AWS_PROFILE) をプロキシだけに渡す。
# クライアント (AWS CLI) は、環境変数をすべて消し、仮の認証情報だけを持たせて動かす。
# プロキシが署名を付け直した要求を、AWS が受け付けるかを見る。
#
# 使い方:
#   AWS_PROFILE=<署名に使うプロファイル> bash verify/awssign/verify.sh
#
# 行うこと:
#   - 読み取りの操作 (身元、ログ、メトリクス、待ち行列、パラメーター、EC2)
#   - S3 の読み書き。確認用のバケットを1つ作り、ファイルを置いて読み戻し、最後にバケットごと消す
#   - 通してはいけない要求が、拒否されること
#   - 持ち込んだ別の認証情報が、使われないこと (OTHER_PROFILE。既定は agentbox-demo-dev)
#
# 必要なもの: aws (v2)、python3、curl。初回は、mitmproxy と boto3 を out/venv に入れる。
# 結果は verify/awssign/out/result.txt に残る (.gitignore の対象)。
set -uo pipefail

: "${AWS_PROFILE:?署名に使うプロファイルを AWS_PROFILE に指定してください}"
here=$(cd "$(dirname "$0")" && pwd)
out="$here/out"
work=$(mktemp -d)
mkdir -p "$out" "$work/home"
exec > >(tee "$out/result.txt") 2>&1

if [ ! -x "$out/venv/bin/mitmdump" ]; then
  python3 -m venv "$out/venv"
  "$out/venv/bin/pip" install --quiet mitmproxy boto3
fi
port=${AGENTBOX_PORT:-18081}
name=${AGENTBOX_NAME:-agentbox}
other_profile=${OTHER_PROFILE:-agentbox-demo-dev}
region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
export AWS_PAGER=""

echo "# 署名の付け直しの検証 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
account=$(aws sts get-caller-identity --query Account --output text) ||
  { echo "AWS にログインできていません。aws sso login --profile $AWS_PROFILE を実行してください"; exit 2; }
echo "プロキシが署名に使うアカウント: $account"
echo "リージョン: $region"

rm -f "$out/flows.jsonl"
AGENTBOX_SIGN_REGION=$region AGENTBOX_SIGN_LOG="$out/flows.jsonl" \
  "$out/venv/bin/mitmdump" -q --listen-host 127.0.0.1 -p "$port" --set confdir="$work/mitm" \
  -s "$here/resign.py" > "$work/mitm.log" 2>&1 &
proxy_pid=$!
bucket=""
cleanup() {
  kill "$proxy_pid" 2>/dev/null || true
  # 確認用のバケットが残っていれば、本物の認証情報で直接消す。
  if [ -n "$bucket" ] && aws s3api head-bucket --bucket "$bucket" > /dev/null 2>&1; then
    aws s3 rb "s3://$bucket" --force > /dev/null 2>&1 && echo "(確認用のバケットを片付けました)"
  fi
  rm -rf "$work"
}
trap cleanup EXIT

ca="$work/mitm/mitmproxy-ca-cert.pem"
for _ in $(seq 60); do
  if [ -f "$ca" ] && (echo > "/dev/tcp/127.0.0.1/$port") 2>/dev/null; then break; fi
  sleep 0.5
done
[ -f "$ca" ] || { echo "プロキシが起動しませんでした"; cat "$work/mitm.log"; exit 2; }

# クライアントの環境。本物の認証情報も、ふだんの設定 (~/.aws) も見えない。
plain=(env -i PATH="$PATH" HOME="$work/home" AWS_DEFAULT_REGION="$region" AWS_PAGER=""
  AWS_EC2_METADATA_DISABLED=true)
# プロキシを通すときだけ、プロキシの証明書を信頼させる。直接つなぐときは、通常の証明書で確かめる。
base=("${plain[@]}" AWS_CA_BUNDLE="$ca")
placeholder=(AWS_ACCESS_KEY_ID=AKIAPLACEHOLDER000000 AWS_SECRET_ACCESS_KEY=placeholder-placeholder-placeholder)
via=(HTTPS_PROXY="http://127.0.0.1:$port")
client=("${base[@]}" "${placeholder[@]}" "${via[@]}")

passed=0
failed=0
# check <ok|fail> <名前> <コマンド...>  コマンドの成否が、期待どおりかを見る。
check() {
  local expect=$1 title=$2 got=fail
  shift 2
  if "$@" > "$work/last.txt" 2>&1; then got=ok; fi
  if [ "$got" = "$expect" ]; then
    echo "成立    $title"
    passed=$((passed + 1))
  else
    echo "不成立  $title"
    tail -n 4 "$work/last.txt" | cut -c1-300 | sed 's/^/          /'
    failed=$((failed + 1))
  fi
}
same() { [ "$1" = "$2" ]; }

echo
echo "## 前提"
"${plain[@]}" "${placeholder[@]}" aws sts get-caller-identity > "$work/direct.txt" 2>&1
check ok "仮の認証情報は、プロキシを通さなければ、AWS に拒否される" \
  grep -e InvalidClientTokenId -e SignatureDoesNotMatch -e AuthFailure "$work/direct.txt"

echo
echo "## 読み取りの操作"
seen=$("${client[@]}" aws sts get-caller-identity --query Account --output text 2> "$work/last.txt")
check ok "身元の確認。プロキシのアカウントとして扱われる (${seen:-失敗})" same "$seen" "$account"
check ok "ログのグループの一覧" "${client[@]}" aws logs describe-log-groups --limit 5
group="/aws/lambda/$name-control"
check ok "ログの検索 (filter-log-events)" \
  "${client[@]}" aws logs filter-log-events --log-group-name "$group" --limit 5 \
  --filter-pattern '?START ?"日本語 *"'
now=$(date +%s)
query=$("${client[@]}" aws logs start-query --log-group-name "$group" \
  --start-time $((now - 86400)) --end-time "$now" \
  --query-string 'fields @timestamp, @message | filter @message like /REPORT/ | limit 5' \
  --query queryId --output text 2> "$work/last.txt")
check ok "ログの集計の開始 (start-query)" test -n "$query"
sleep 3
check ok "ログの集計の結果 (get-query-results)" "${client[@]}" aws logs get-query-results --query-id "$query"
check ok "メトリクスの一覧" "${client[@]}" aws cloudwatch list-metrics --namespace AWS/Lambda
start=$(python3 -c 'import datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ"))')
end=$(python3 -c 'import datetime as d; print(d.datetime.now(d.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))')
check ok "メトリクスの値 (get-metric-statistics)" \
  "${client[@]}" aws cloudwatch get-metric-statistics --namespace AWS/Lambda --metric-name Invocations \
  --dimensions "Name=FunctionName,Value=$name-patrol" --start-time "$start" --end-time "$end" \
  --period 3600 --statistics Sum
check ok "待ち行列の一覧" "${client[@]}" aws sqs list-queues --queue-name-prefix "$name"
check ok "パラメーターの読み出し" \
  "${client[@]}" aws ssm get-parameter --name "/$name/proxy-ca" --query Parameter.Name
check ok "EC2 の一覧" "${client[@]}" aws ec2 describe-instances --max-items 1 --query 'Reservations[0].OwnerId'

echo
echo "## S3 の読み書き"
bucket="$name-signcheck-$account-$RANDOM"
key="dir with space/日本語 +&=.txt"
python3 -c 'import os,sys; sys.stdout.buffer.write(os.urandom(20*1024*1024))' > "$work/big.bin"
check ok "バケットの作成" "${client[@]}" aws s3api create-bucket --bucket "$bucket" \
  --create-bucket-configuration "LocationConstraint=$region"
check ok "小さいファイルの送信" "${client[@]}" aws s3 cp "$here/resign.py" "s3://$bucket/$key"
check ok "小さいファイルの受信" "${client[@]}" aws s3 cp "s3://$bucket/$key" "$work/small.back"
check ok "小さいファイルの中身が、元と一致する" cmp "$here/resign.py" "$work/small.back"
check ok "大きいファイルの送信 (20MB、分割)" "${client[@]}" aws s3 cp "$work/big.bin" "s3://$bucket/big/file.bin"
check ok "大きいファイルの受信" "${client[@]}" aws s3 cp "s3://$bucket/big/file.bin" "$work/big.back"
check ok "大きいファイルの中身が、元と一致する" cmp "$work/big.bin" "$work/big.back"
check ok "一覧 (接頭辞に空白と記号)" "${client[@]}" aws s3 ls "s3://$bucket/dir with space/"
check ok "削除" "${client[@]}" aws s3 rm "s3://$bucket" --recursive
check ok "バケットの削除" "${client[@]}" aws s3api delete-bucket --bucket "$bucket"

echo
echo "## 通してはいけない要求"
code() { curl -s -o /dev/null -w '%{http_code}' --cacert "$ca" -x "http://127.0.0.1:$port" "$1" || true; }
check ok "署名のない要求は、403" same "$(code "https://logs.$region.amazonaws.com/")" 403
check ok "URL に署名を埋め込んだ要求は、403" \
  same "$(code "https://$bucket.s3.$region.amazonaws.com/a?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc")" 403
check fail "別のリージョン (us-east-1) は、通らない" \
  "${client[@]}" aws sts get-caller-identity --region us-east-1
check fail "全リージョン共通の API (IAM) は、通らない" "${client[@]}" aws iam list-roles --max-items 1
check fail "許可していないサービス (DynamoDB) は、通らない" "${client[@]}" aws dynamodb list-tables
check fail "AWS 以外の宛先は、通らない" \
  curl -sf -o /dev/null --cacert "$ca" -x "http://127.0.0.1:$port" https://example.com/

echo
echo "## 持ち込んだ別の認証情報"
other=$(aws configure export-credentials --profile "$other_profile" --format env-no-export 2> /dev/null || true)
if [ -z "$other" ]; then
  echo "省略    プロファイル $other_profile の認証情報を取得できませんでした (aws sso login --profile $other_profile)"
else
  # shellcheck disable=SC2086
  direct=$("${plain[@]}" $other aws sts get-caller-identity --query Account --output text 2> /dev/null)
  # shellcheck disable=SC2086
  through=$("${base[@]}" "${via[@]}" $other aws sts get-caller-identity --query Account --output text 2> "$work/last.txt")
  echo "        直接使った場合のアカウント: ${direct:-失敗}"
  echo "        プロキシを通した場合のアカウント: ${through:-失敗}"
  check ok "持ち込んだ認証情報は捨てられ、プロキシのアカウントとして扱われる" same "$through" "$account"
  check ok "持ち込んだ認証情報は、直接なら別のアカウントとして使える (確認の前提)" \
    test -n "$direct" -a "$direct" != "$account"
fi

echo
echo "## 集計"
python3 - "$out/flows.jsonl" <<'PY'
import collections, json, sys
rows = [json.loads(line) for line in open(sys.argv[1])]
signed = [row for row in rows if row.get("resigned")]
print(f"署名し直した要求: {len(signed)} 件")
print("サービスごと:", dict(collections.Counter(row["service"] for row in signed)))
print("AWS の応答:", dict(collections.Counter(str(row.get("status", row.get("error", "?"))) for row in signed)))
print("小分けの送信を戻した要求:", sum(1 for row in signed if row.get("decoded_chunks")), "件")
print("通さなかった要求:", dict(collections.Counter(row["refused"] for row in rows if "refused" in row)))
PY
echo
echo "成立 $passed 件、不成立 $failed 件"
[ "$failed" = 0 ] && echo "判定: 成立" || echo "判定: 不成立"
echo "# 終わり"
