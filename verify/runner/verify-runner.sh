#!/usr/bin/env bash
# agentbox.claude_runner が、認証情報を差し替えるプロキシ経由で、本物の Claude Code を
# 期待どおりに動かせるかを確かめます。確かめる項目は runner_check.py を見てください。
#
# 事前に必要なもの: mitmdump (mitmproxy)、claude (Claude Code)、python3
# 使い方:
#   read -rs AGENTBOX_REAL_TOKEN && export AGENTBOX_REAL_TOKEN
#   nix run .#verify-runner
#   unset AGENTBOX_REAL_TOKEN
#
# 本物のトークンはプロキシ (mitmdump) だけに渡します。確認用のスクリプトと
# Claude Code には渡しません。
#
# 記録は、このディレクトリの out/<日時>/ に残ります。記録には、認証情報の値と
# リクエストの本文を含めません。
set -euo pipefail

: "${AGENTBOX_REAL_TOKEN:?AGENTBOX_REAL_TOKEN に本物のトークンを設定してください}"

here=$(cd "$(dirname "$0")" && pwd)
proxy_dir="$here/../../proxy"
port=${AGENTBOX_PORT:-18080}
work=$(mktemp -d)
out="$here/out/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$out"
ca="$work/mitm/mitmproxy-ca-cert.pem"

# shellcheck disable=SC2086
mitmdump -q --listen-host 127.0.0.1 -p "$port" \
  --set confdir="$work/mitm" \
  -s "$proxy_dir/agentbox_proxy.py" \
  --set agentbox_rules="${AGENTBOX_RULES:-$proxy_dir/rules.example.json}" \
  --set agentbox_log="$out/flows.jsonl" \
  ${MITMDUMP_EXTRA_ARGS:-} &
proxy_pid=$!
trap 'kill "$proxy_pid" 2>/dev/null || true' EXIT

for _ in $(seq 1 60); do
  if [ -f "$ca" ] && (echo > "/dev/tcp/127.0.0.1/$port") 2>/dev/null; then break; fi
  sleep 0.5
done
[ -f "$ca" ] || { echo "プロキシが起動しませんでした" >&2; exit 2; }

set +e
env -u AGENTBOX_REAL_TOKEN python3 "$here/runner_check.py" \
  --proxy "http://127.0.0.1:$port" --ca "$ca" \
  --work-dir "$work" --out-dir "$out" "$@" | tee "$out/summary.txt"
status=${PIPESTATUS[0]}
set -e

echo
echo "記録: $out"
exit "$status"
