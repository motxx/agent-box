#!/usr/bin/env bash
# 署名の付け直しを、AWS を使わずに手元で確かめる。
#
# 仮の認証情報を持ったクライアント (boto3 と AWS CLI) が、プロキシ越しに AWS の操作を呼ぶ。
# プロキシは署名を付け直し、AWS の代わりの受け口 (fake_aws.py) が、届いた署名を
# 別の実装で計算し直して確かめる。
#
# 使い方:
#   bash verify/awssign/local.sh
# 必要なもの: python3。初回は、mitmproxy と boto3 と awscli を out/venv に入れる。
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
out="$here/out"
work=$(mktemp -d)
mkdir -p "$out" "$work/home"
if [ ! -x "$out/venv/bin/mitmdump" ] || [ ! -x "$out/venv/bin/aws" ]; then
  python3 -m venv "$out/venv"
  "$out/venv/bin/pip" install --quiet mitmproxy boto3 awscli
fi
bin="$out/venv/bin"
port=${AGENTBOX_PORT:-18081}
fake_port=${AGENTBOX_FAKE_PORT:-19443}
region=ap-northeast-1

export EXPECT_ACCESS_KEY=AKIAREALREALREALREAL
export EXPECT_SECRET_KEY=realsecretrealsecretrealsecretrealsecret
export EXPECT_TOKEN=realtoken123
"$bin/python" "$here/fake_aws.py" "$fake_port" "$work/verify.jsonl" &
fake_pid=$!
env -u HTTPS_PROXY -u https_proxy -u HTTP_PROXY -u http_proxy \
  AWS_ACCESS_KEY_ID=$EXPECT_ACCESS_KEY AWS_SECRET_ACCESS_KEY=$EXPECT_SECRET_KEY \
  AWS_SESSION_TOKEN=$EXPECT_TOKEN AWS_EC2_METADATA_DISABLED=true \
  AGENTBOX_SIGN_REGION=$region AGENTBOX_SIGN_LOG="$work/proxy.jsonl" \
  AGENTBOX_SIGN_TEST_UPSTREAM="127.0.0.1:$fake_port" \
  "$bin/mitmdump" -q --listen-host 127.0.0.1 -p "$port" --set confdir="$work/mitm" \
  --set connection_strategy=lazy -s "$here/resign.py" > "$work/mitm.log" 2>&1 &
proxy_pid=$!
trap 'kill "$proxy_pid" "$fake_pid" 2>/dev/null || true; rm -rf "$work"' EXIT

ca="$work/mitm/mitmproxy-ca-cert.pem"
for _ in $(seq 60); do
  if [ -f "$ca" ] && (echo > "/dev/tcp/127.0.0.1/$port") 2>/dev/null; then break; fi
  sleep 0.5
done
[ -f "$ca" ] || { echo "プロキシが起動しませんでした" >&2; cat "$work/mitm.log" >&2; exit 2; }

client=(env -i PATH="$PATH" HOME="$work/home" HTTPS_PROXY="http://127.0.0.1:$port"
  AWS_CA_BUNDLE="$ca" AWS_DEFAULT_REGION=$region AWS_EC2_METADATA_DISABLED=true
  AWS_ACCESS_KEY_ID=AKIAPLACEHOLDER000000 AWS_SECRET_ACCESS_KEY=placeholder-placeholder-placeholder)

for style in virtual path; do
  "${client[@]}" "$bin/python" "$here/local_clients.py" "$style" > "$work/clients-$style.txt" 2>&1
done
"${client[@]}" "$bin/aws" s3 cp "$here/resign.py" "s3://demo-bucket/cli dir/小 file.txt" > /dev/null
"${client[@]}" "$bin/aws" s3 cp /tmp/agentbox-big.bin s3://demo-bucket/cli/big.bin > /dev/null
"${client[@]}" "$bin/aws" logs describe-log-groups > /dev/null
rm -f /tmp/agentbox-big.bin

code() { curl -s -o /dev/null -w '%{http_code}' --cacert "$ca" -x "http://127.0.0.1:$port" "$1" || true; }
unsigned=$(code "https://logs.$region.amazonaws.com/")
presigned=$(code "https://demo-bucket.s3.$region.amazonaws.com/a?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=abc")
other_region=$(code "https://sts.us-east-1.amazonaws.com/")
not_aws=$(code "https://example.com/")
"${client[@]}" "$bin/aws" dynamodb list-tables > /dev/null 2>&1 && other_service=通った || other_service=拒否

UNSIGNED=$unsigned PRESIGNED=$presigned OTHER_REGION=$other_region NOT_AWS=$not_aws \
  OTHER_SERVICE=$other_service "$bin/python" - "$work/verify.jsonl" <<'PY'
import json, os, sys

rows = [json.loads(line) for line in open(sys.argv[1])]
bad = [row for row in rows if not row["ok"]]
leftover = [row for row in rows if row["transfer_encoding"] or row["content_encoding"] or row["has_decoded_length"]]
checks = [
    ("署名が、別の実装での計算と一致する", f"{len(rows) - len(bad)}/{len(rows)} 件", not bad and len(rows) >= 40),
    ("小分けの送信が、元の本文に戻されている", f"残り {len(leftover)} 件", not leftover),
    ("署名のない要求を、通さない", os.environ["UNSIGNED"], os.environ["UNSIGNED"] == "403"),
    ("URL に署名を埋め込んだ要求を、通さない", os.environ["PRESIGNED"], os.environ["PRESIGNED"] == "403"),
    ("別のリージョンの宛先を、通さない", os.environ["OTHER_REGION"], os.environ["OTHER_REGION"] == "000"),
    ("AWS 以外の宛先を、通さない", os.environ["NOT_AWS"], os.environ["NOT_AWS"] == "000"),
    ("許可していないサービスを、通さない", os.environ["OTHER_SERVICE"], os.environ["OTHER_SERVICE"] == "拒否"),
]
for name, detail, passed in checks:
    print(f"{'成立' if passed else '不成立'}  {name} ({detail})")
for row in bad:
    print("  不一致:", row)
sys.exit(0 if all(passed for _, _, passed in checks) else 1)
PY
