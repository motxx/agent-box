#!/usr/bin/env bash
# 仮の値だけを持たせた Codex が、認証情報を差し替えるプロキシ経由で
# 応答を返すかを確認します。
#
# 事前に必要なもの: mitmdump (mitmproxy)、codex、python3
# 使い方:
#   export AGENTBOX_REAL_CODEX_TOKEN='<ChatGPT の管理画面で発行したアクセストークン>'
#   ./verify-codex.sh
#
# AGENTBOX_PARALLEL=2 のように数を指定すると、その数の Codex を同時に動かします。
# 1本のトークンを、複数の Agent Box から同時に使えるかを確かめるためです。
#
# 本物のトークンはプロキシ (mitmdump) だけに渡します。Codex は環境変数を
# すべて消した状態で起動するため、本物のトークンも普段のログイン情報も見えません。
set -euo pipefail

: "${AGENTBOX_REAL_CODEX_TOKEN:?AGENTBOX_REAL_CODEX_TOKEN に本物のトークンを設定してください}"

here=$(cd "$(dirname "$0")" && pwd)
port=${AGENTBOX_PORT:-18080}
parallel=${AGENTBOX_PARALLEL:-1}
work=$(mktemp -d)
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

run_codex() {
  local home="$work/home$1" cwd="$work/cwd$1"
  mkdir -p "$home/.codex" "$cwd"
  cd "$cwd" && env -i \
    HOME="$home" \
    CODEX_HOME="$home/.codex" \
    PATH="$PATH" \
    TERM=dumb \
    HTTPS_PROXY="http://127.0.0.1:$port" \
    HTTP_PROXY="http://127.0.0.1:$port" \
    SSL_CERT_FILE="$ca" \
    CODEX_ACCESS_TOKEN=at-agent-box-placeholder \
    codex exec --json --skip-git-repo-check \
      "${AGENTBOX_PROMPT:-Reply with exactly: OK}" < /dev/null > "$work/codex$1.jsonl"
}

pids=()
for n in $(seq 1 "$parallel"); do
  run_codex "$n" &
  pids+=("$!")
done
failed=0
for n in $(seq 1 "$parallel"); do
  set +e
  wait "${pids[$((n - 1))]}"
  status=$?
  set -e
  echo "■ Codex の出力 ($n / $parallel、終了コード: $status)"
  cat "$work/codex$n.jsonl"
  grep -q '"type":"turn.completed"' "$work/codex$n.jsonl" || failed=1
  echo
done

if printf '%s' "$AGENTBOX_REAL_CODEX_TOKEN" | grep -rqF -f - "$work"/home* "$work"/codex*.jsonl 2>/dev/null; then
  echo "■ 不成立: 本物のトークンが、Codex の側のファイルに残っています。" >&2
  failed=1
fi

sleep 1
python3 "$here/summarize.py" "$log" /backend-api/codex/responses && verdict=0 || verdict=$?
[ "$failed" = 0 ] || { echo "  不成立: 応答を完了しなかった Codex があります。"; verdict=1; }
echo
echo "記録ファイル: $log"
exit "$verdict"
