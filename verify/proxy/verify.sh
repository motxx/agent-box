#!/usr/bin/env bash
# 仮の値だけを持たせた Claude Code が、認証情報を差し替えるプロキシ経由で
# 応答を返すかを確認します。
#
# 事前に必要なもの: mitmdump (mitmproxy)、claude (Claude Code)、python3
# 使い方:
#   export AGENTBOX_REAL_TOKEN='<claude setup-token で発行したトークン>'
#   ./verify.sh
#
# 本物のトークンはプロキシ (mitmdump) だけに渡します。Claude Code は環境変数を
# すべて消した状態で起動するため、本物のトークンも普段のログイン情報も見えません。
set -euo pipefail

: "${AGENTBOX_REAL_TOKEN:?AGENTBOX_REAL_TOKEN に本物のトークンを設定してください}"

here=$(cd "$(dirname "$0")" && pwd)
port=${AGENTBOX_PORT:-18080}
work=$(mktemp -d)
mkdir -p "$work/home" "$work/cwd"
ca="$work/mitm/mitmproxy-ca-cert.pem"
log="$work/flows.jsonl"

# shellcheck disable=SC2086
mitmdump -q --listen-host 127.0.0.1 -p "$port" \
  --set confdir="$work/mitm" \
  -s "$here/../../proxy/agentbox_proxy.py" \
  --set agentbox_rules="${AGENTBOX_RULES:-$here/../../proxy/rules.example.json}" \
  --set agentbox_log="$log" \
  ${MITMDUMP_EXTRA_ARGS:-} &
proxy_pid=$!
trap 'kill "$proxy_pid" 2>/dev/null || true' EXIT

for _ in $(seq 1 60); do
  if [ -f "$ca" ] && (echo > "/dev/tcp/127.0.0.1/$port") 2>/dev/null; then break; fi
  sleep 0.5
done
[ -f "$ca" ] || { echo "プロキシが起動しませんでした" >&2; exit 2; }

echo "■ Claude Code の出力"
set +e
(
  cd "$work/cwd" && env -i \
    HOME="$work/home" \
    CLAUDE_CONFIG_DIR="$work/home/.claude" \
    PATH="$PATH" \
    TERM=dumb \
    HTTPS_PROXY="http://127.0.0.1:$port" \
    NODE_EXTRA_CA_CERTS="$ca" \
    CLAUDE_CODE_OAUTH_TOKEN=agent-box-placeholder \
    claude -p "${AGENTBOX_PROMPT:-Reply with exactly: OK}" < /dev/null
)
claude_status=$?
set -e
echo "(claude の終了コード: $claude_status)"
echo

sleep 1
python3 "$here/summarize.py" "$log" && verdict=0 || verdict=$?
echo
echo "記録ファイル: $log"
exit "$verdict"
