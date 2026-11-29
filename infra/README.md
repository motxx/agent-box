# AWS への配置

OpenTofu で、土台を作ります。セッションごとのEC2は、管理の関数が作ります。

## 作るもの

| 部品 | 内容 |
|---|---|
| ネットワーク | プロキシの区画と、Agent Box の区画。Agent Box の区画には、外への経路がない |
| プロキシ | 常設のEC2 と、固定のアドレス。規則は、起動時の情報で渡す |
| 待ち行列 | 管理の受信箱、答えの待ち行列、失敗した件の移し先 |
| 管理の記録 | DynamoDB の表 |
| 管理と見回り | Lambda の関数 |
| Agent Box | 起動テンプレートと、プロキシが引き受けるロール。EC2 には、ロールを付けない |
| ほかのアカウントのロール | `modules/target-role`。相手のアカウントで使う。変数 `aws_roles` と `presets` で、プロキシの規則に入れる |

## 手順

1. 本物のトークンを、Parameter Store に登録します。OpenTofu には渡しません。
   次のコマンドは、入力した文字を画面に表示しません。

   ```sh
   read -rs TOKEN
   aws ssm put-parameter --name /agentbox/anthropic-token --type SecureString --value "$TOKEN"
   unset TOKEN
   ```

   Codex を使う場合は、Codex のアクセストークンを `/agentbox/codex-token` に同じように登録し、
   変数 `box_runner` を `codex` にします。

2. GitHub Actions が AWS に入るためのロールを作ります。最初の1回だけ行います。

   ```sh
   cd infra/github-oidc
   cp example.tfvars local.auto.tfvars   # リージョンと、リポジトリの名前を書く
   tofu init
   tofu apply
   tofu output -raw role_arn
   cd ../..
   ```

   GitHub のリポジトリの Settings > Secrets and variables > Actions に、次の2つを登録します。

   | 名前 | 置き場所 | 値 |
   |---|---|---|
   | `AWS_ROLE_ARN` | Secrets | 上で表示された値 |
   | `AWS_REGION` | Variables | リージョン |

   ロールの値は、AWS のアカウント番号を含みます。Secrets に置くと、実行の記録では伏せ字になります。

   2026年7月15日より後に作ったリポジトリでは、`github_subject_prefix` の指定も要ります。
   値は、次のコマンドで得られます。

   ```sh
   gh api repos/<owner>/<repo>/actions/oidc/customization/sub --jq .sub_claim_prefix
   ```

   アカウントに GitHub 用の OIDC プロバイダーがすでにある場合は、`create_oidc_provider = false` を書き足します。

3. マシンイメージを作り、取り込みます。GitHub の Actions で「image」を手動で実行します。
   終わると、実行結果の Summary に、プロキシと Agent Box のイメージの識別子 (`ami-...`) が表示されます。

4. `example.tfvars` を複製して、リージョンとイメージの識別子を書きます。

   ```sh
   cd infra
   cp example.tfvars local.auto.tfvars
   ```

5. 適用します。

   ```sh
   tofu init
   tofu apply
   ```

6. 手元のコマンドで、指示を入れます。

   ```sh
   eval "$(tofu output -raw cli_env)"
   cd ..
   python3 -m agentbox.cli send "Reply with exactly: OK"
   python3 -m agentbox.cli watch
   ```

   最初の指示では、EC2 の作成と起動を待ちます。答えが届くまで、数分かかります。

7. ほかのアカウントのロールを使う場合は、相手のアカウントで `modules/target-role` を適用します。
   `proxy_role_arn` と `proxy_public_ip` には、`tofu output` の同じ名前の値を渡します。
   できたロールを、変数 `aws_roles` と `presets` に書いて、もう一度適用します。
   書き方の例は `verify/aws/demo/` にあります。定型を指定してセッションを始めるには、
   `python3 -m agentbox.cli send -p <定型> "指示"` を使います。

## 片付け

セッションごとのEC2と待ち行列は、管理の関数が作ったものです。`tofu destroy` では消えません。
先に、管理の記録、待ち行列、EC2の順に消します。EC2だけを先に終了すると、見回りが作り直そうとします。
手順は [docs/operations.md](../docs/operations.md#片付け) にあります。

## 既知の制限

- 答えの待ち行列には、どの Agent Box からも書けます。
- 名前解決を経由した持ち出しは、塞いでいません。
- プロキシの記録 (`/var/lib/agentbox-proxy/flows.jsonl`) は、増え続けます。保管の方針は未定です。

制限の全体は [docs/status.md](../docs/status.md) にあります。
