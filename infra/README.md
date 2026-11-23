# AWS への配置

OpenTofu で、土台を作ります。セッションごとのEC2は、管理の関数が作ります。

## 作るもの

| 部品 | 内容 |
|---|---|
| ネットワーク | プロキシの区画と、Agent Box の区画。Agent Box の区画には、外への経路がない |
| プロキシ | 常設のEC2 |
| 待ち行列 | 管理の受信箱、答えの待ち行列、失敗した件の移し先 |
| 管理の記録 | DynamoDB の表 |
| 管理と見回り | Lambda の関数 |
| Agent Box | 起動テンプレートとロール |

## 手順

1. 本物のトークンを、Parameter Store に登録します。OpenTofu には渡しません。
   次のコマンドは、入力した文字を画面に表示しません。

   ```sh
   read -rs TOKEN
   aws ssm put-parameter --name /agentbox/anthropic-token --type SecureString --value "$TOKEN"
   unset TOKEN
   ```

2. マシンイメージを作り、取り込みます。表示された識別子を控えます。

   ```sh
   bash scripts/upload-image.sh proxy
   bash scripts/upload-image.sh box
   ```

3. `example.tfvars` を複製して、リージョンとイメージの識別子を書きます。

   ```sh
   cd infra
   cp example.tfvars local.auto.tfvars
   ```

4. 適用します。

   ```sh
   tofu init
   tofu apply
   ```

5. 手元のコマンドで、指示を入れます。

   ```sh
   eval "$(tofu output -raw cli_env)"
   cd ..
   python3 -m agentbox.cli send "Reply with exactly: OK"
   python3 -m agentbox.cli watch
   ```

   最初の指示では、EC2 の作成と起動を待ちます。答えが届くまで、数分かかります。

## 片付け

セッションごとのEC2と待ち行列は、管理の関数が作ったものです。`tofu destroy` では消えません。
先に、`agentbox:session` の目印が付いたEC2を終了し、名前が `agentbox-s-` で始まる待ち行列を消します。

## 既知の制限

- Agent Box のロールは、すべてのセッションの待ち行列を読めます。自分のセッションに絞る方法は、未確認です。
- 名前解決を経由した持ち出しは、塞いでいません。
- プロキシの記録 (`/var/lib/agentbox-proxy/flows.jsonl`) は、増え続けます。保管の方針は未定です。
