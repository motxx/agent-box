# はじめかた

自分の AWS アカウントに Agent Box を置いて、指示を入れるまでの手順です。

## 必要なもの

- **AWS アカウント**：エージェント専用のものを勧めます。EC2 は x86_64 を使います。
- **エージェントの認証情報**：動かすエージェント（Claude Code か Codex）のトークン。それぞれの提供元の手順で、自分で発行します。
- **GitHub のリポジトリ**：このリポジトリの複製。マシンイメージを、GitHub Actions で作ります。
- **手元の道具**：[Nix](https://nixos.org/)。`nix run .#<名前>` は、AWS CLI v2、[OpenTofu](https://opentofu.org/)、`gh`、`jq`、Python と `boto3` を、決まった版でそろえてから `verify/aws/` のスクリプトを実行します。使える名前は、`nix flake show` で一覧できます。Nix を使わない場合は、これらの道具を自分で入れ、`bash verify/aws/infra.sh --apply` のようにスクリプトを直接実行します。

```sh
aws sts get-caller-identity   # 使うアカウントに入れていることを確かめる
```

## 手順

`verify/aws/` のスクリプトで、順に進めます。どのスクリプトも、`--apply` を付けないと、作るものを表示するだけです。結果は `verify/aws/out/` に残ります（Git の管理の外）。一つずつ手で進める手順は、[infra/README.md](../infra/README.md) にあります。

### 1. 本物のトークンを登録する

OpenTofu には渡しません。次のコマンドは、入力した文字を画面に表示しません。

```sh
read -rs TOKEN
aws ssm put-parameter --name /agentbox/anthropic-token --type SecureString --value "$TOKEN"
unset TOKEN
```

Codex を使う場合は、Codex のアクセストークンを別の名前で登録します。Claude だけを使うなら、登録しなくて構いません。

```sh
read -rs TOKEN
aws ssm put-parameter --name /agentbox/codex-token --type SecureString --value "$TOKEN"
unset TOKEN
```

アクセストークンは、発行した本人の利用として扱われます。1本を複数人で共有しないでください。期限が来たら、[発行し直して入れ替えます](operations.md#codex-のアクセストークンを入れ替える)。

### 2. いまの状態を確かめる

```sh
AWS_PROFILE=<名前> nix run .#preflight
```

### 3. マシンイメージを作る

GitHub Actions が AWS に入るためのロールを作り、プロキシと Agent Box のイメージを作って取り込みます。30分ほどかかります。

```sh
AWS_PROFILE=<名前> nix run .#image -- <owner>/<repo> --apply
```

### 4. 土台を作る

ネットワーク、プロキシ、待ち行列、管理と見回りを作ります。ここから、プロキシの費用がかかり始めます。

```sh
AWS_PROFILE=<名前> nix run .#infra -- --apply
```

Agent Box は、既定では Claude Code を動かします。Codex を動かすには、`infra/` の変数 `box_runner` を `codex` にします。どちらを動かすかは土台ごとに決まり、セッションごとには選べません。

### 5. 指示を入れる

```sh
AWS_PROFILE=<名前> nix run .#session -- new "Reply with exactly: OK"
AWS_PROFILE=<名前> nix run .#session -- say "What did I ask you before?"
AWS_PROFILE=<名前> nix run .#session -- status
```

最初の指示では、EC2 の作成と起動を待ちます。答えが届くまで、数分かかります。

### 6. 隔離を確かめる

Agent Box と同じ区画に、確認用の EC2 を1台だけ動かし、禁止されているはずの操作を試します。エージェントには頼みません。エージェントが断ることがあり、結果が判断に左右されるためです。

```sh
AWS_PROFILE=<名前> nix run .#deny -- --apply
```

| 番号 | 確かめること |
|---|---|
| 01〜03 | プロキシを通さないと、外にも、AWS の API にも、プロキシのほかのポートにも届かない |
| 04〜05 | プロキシが、規則にない宛先を拒否する |
| 06〜07 | EC2 に本物の認証情報がない。受け取る証明書に、秘密の部分が含まれない |
| 08〜12 | 規則にない AWS のサービス、署名のない要求、宛先と合わない署名を、プロキシが通さない |
| 13〜20 | ほかの EC2、ほかのセッションの待ち行列、セッションの目印の書き換えは、権限で拒否される |
| 21〜22 | 自分の状態の報告と、自分の停止はできる |

### 7. ほかのアカウントのロールを使う（任意）

ダミーの開発環境と本番環境を、別のアカウントに作って確かめます。小さなリソースと、Agent Box から使うロールを置きます。

```sh
AWS_PROFILE=<名前> nix run .#demo -- --apply     # ダミーの環境とロールを作る
AWS_PROFILE=<名前> nix run .#infra -- --apply    # プロキシの規則に反映する
AWS_PROFILE=<名前> nix run .#cross -- --apply    # 確かめる
```

`cross.sh` は、開発環境は読み書きでき、本番環境は読めるが書けず、定型にないロールは使えないことを確かめます。定型を指定してセッションを始めるには、`AGENTBOX_PRESET=readonly` を付けて `session.sh new` を実行します。

[← README に戻る](../README.md)
