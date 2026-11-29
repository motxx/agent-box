"""agentbox_proxy.py の記録ファイルを要約し、差し替えが成立したかを判定します。

使い方: python3 summarize.py flows.jsonl [応答を得るパス]

応答を得るパスを省くと、Claude Code の /v1/messages を見ます。
"""

import collections
import json
import sys


def _error_message(body: str) -> str:
    """エラー文から、リクエストごとに変わる番号を除いた本文だけを取り出します。"""
    try:
        error = json.loads(body).get("error", {})
        return f"{error.get('type')}: {error.get('message')}"
    except (ValueError, AttributeError):
        return body


def main(path: str, target: str = "/v1/messages") -> int:
    connects = collections.Counter()
    requests = collections.Counter()
    messages = []
    errors = collections.Counter()

    with open(path, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r["event"] == "connect":
                connects[(r["host"], "拒否" if r.get("blocked") else "許可")] += 1
                continue
            if r.get("blocked"):
                requests[("-", r["host"], "-", "-", "拒否")] += 1
                continue
            incoming = ",".join(f"{k}={v}" for k, v in (r.get("incoming") or {}).items())
            swapped = "差し替えあり" if r.get("injected") else "差し替えなし"
            status = r.get("status", r.get("error"))
            requests[(r.get("method"), r.get("host"), r.get("path"), incoming, f"{swapped} / 応答 {status}")] += 1
            if r.get("path") == target:
                messages.append(r)
            if r.get("error_body"):
                errors[_error_message(r["error_body"])] += 1

    print("■ 接続した宛先 (回数)")
    for (host, verdict), n in sorted(connects.items()):
        print(f"  {host}: {verdict} {n}回")

    print("\n■ リクエスト (回数 / メソッド / 宛先 / パス / 受け取った認証ヘッダー / 結果)")
    for key, n in sorted(requests.items(), key=str):
        print(f"  {n}回  " + "  ".join(str(k) for k in key))

    if errors:
        print("\n■ 宛先が返したエラー文")
        for body, n in errors.items():
            print(f"  {n}回  {body}")

    print("\n■ 判定")
    # 101 は、WebSocket への切り替え。Codex は、応答を WebSocket で受け取る。
    ok = [m for m in messages if m.get("injected") and m.get("status") in (200, 101)]
    if ok:
        print(f"  成立: 仮の値を差し替えた {target} のリクエストが、状態コード {ok[0]['status']} で応答されました。")
        return 0
    if not messages:
        print(f"  不成立: {target} へのリクエストが記録されていません。")
    elif not any(m.get("injected") for m in messages):
        print(f"  不成立: {target} のリクエストに仮の値が入っておらず、差し替えが行われていません。")
    else:
        statuses = sorted({str(m.get("status", m.get("error"))) for m in messages})
        print(f"  不成立: 差し替えは行われましたが、宛先の応答は {', '.join(statuses)} でした。")
    return 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
