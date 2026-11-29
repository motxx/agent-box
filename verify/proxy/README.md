# Agent Box プロキシ方式の検証

仮の値だけを持たせた Claude Code が、認証情報を差し替えるプロキシ経由で応答を返すかを、手元のマシンで確認します。

## 必要なもの

- [Nix](https://nixos.org/)。`nix run` が、次の3つをそろえます。Nix を使わない場合は、自分で入れて `bash verify/proxy/verify.sh` を実行します。
  - `mitmdump`（mitmproxy に含まれるコマンド。通信を復号して書き換えるプロキシ）
  - `claude`（Claude Code）
  - `python3`
- Claude Code のトークン（提供元の手順で発行したもの）

## 手順

1. 提供元の手順で、Claude Code のトークンを発行します。

2. トークンを環境変数に設定します。次のコマンドは入力した文字を画面に表示せず、シェルの履歴にも残しません。実行後にトークンを貼り付けて Enter を押します。

   ```bash
   read -rs AGENTBOX_REAL_TOKEN && export AGENTBOX_REAL_TOKEN
   ```

3. 検証を実行します。

   ```bash
   nix run .#verify-proxy
   ```

4. 終わったら、環境変数を消します。

   ```bash
   unset AGENTBOX_REAL_TOKEN
   ```

## 結果の読み方

最後に表示される「判定」を見ます。

- **成立**：仮の値を差し替えた `/v1/messages` のリクエストに、状態コード 200 の応答が返りました。プロキシ方式は動作します。
- **不成立**：「宛先が返したエラー文」に、拒否された理由が表示されます。

「リクエスト」の一覧で、`/v1/messages` の行が `authorization=placeholder` かつ「差し替えあり」になっていることも確認します。この表示は、Claude Code が仮の値だけを送り、プロキシが本物の値に置き換えたことを示します。

## ファイル

| ファイル | 役割 |
|---|---|
| `verify.sh` | プロキシと Claude Code を起動し、結果を表示します |
| `verify-codex.sh` | プロキシと Codex を起動し、結果を表示します |
| `../../proxy/agentbox_proxy.py` | mitmproxy に読み込ませる処理。宛先の制限、認証情報の差し替え、記録を行います |
| `../../proxy/rules.example.json` | 許可する宛先と、差し替えの規則 |
| `summarize.py` | 記録ファイルを要約し、成立したかを判定します |

## Codex で確かめる

`verify-codex.sh` は、同じことを Codex で確かめます。`codex` が要ります。アクセストークンは、提供元の管理画面で発行し、`AGENTBOX_REAL_CODEX_TOKEN` に設定します。

```bash
read -rs AGENTBOX_REAL_CODEX_TOKEN && export AGENTBOX_REAL_CODEX_TOKEN
nix run .#verify-proxy-codex
unset AGENTBOX_REAL_CODEX_TOKEN
```

「リクエスト」の一覧で、`auth.openai.com` と `chatgpt.com` の行が `authorization=placeholder` かつ「差し替えあり」になっていることを確認します。「拒否」の行は、規則にない宛先（利用状況の送信など）です。`AGENTBOX_PARALLEL=2` を付けると、2つの Codex を同時に動かします。

## 規則を変える

`proxy/rules.example.json` を複製して編集し、環境変数 `AGENTBOX_RULES` にそのパスを設定して `nix run .#verify-proxy` を実行します。項目の意味は `proxy/agentbox_proxy.py` の先頭に書いてあります。
