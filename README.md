<h1 align="center">
  <br>
  Agent Box
  <br>
</h1>

<h4 align="center">エージェントに AWS の環境を調べさせるための、権限を絞った隔離環境。<a href="https://opentofu.org/" target="_blank">OpenTofu</a> と <a href="https://nixos.org/" target="_blank">NixOS</a> で、自分の AWS アカウントに置きます。</h4>

<p align="center">
  <img src="https://img.shields.io/badge/status-開発の途中-orange.svg" alt="状況: 開発の途中">
  <img src="https://img.shields.io/badge/IaC-OpenTofu-844fba.svg" alt="OpenTofu">
  <img src="https://img.shields.io/badge/OS-NixOS-5277c3.svg" alt="NixOS">
  <img src="https://img.shields.io/badge/model%20checked-TLA%2B-blue.svg" alt="TLA+ でモデル検査">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green.svg" alt="ライセンス: MIT"></a>
</p>

<p align="center">
  <a href="#主な特徴">主な特徴</a> •
  <a href="#使い方">使い方</a> •
  <a href="#文書">文書</a> •
  <a href="#状況">状況</a> •
  <a href="#免責">免責</a> •
  <a href="#クレジット">クレジット</a> •
  <a href="#関連">関連</a> •
  <a href="#ライセンス">ライセンス</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/agent-box-overview-dark.svg">
    <img src="docs/agent-box-overview-light.svg" alt="Agent Box の概要。Agent Box が持つのは仮の認証情報だけ。通信はすべてプロキシを通り、プロキシは、許可した宛先には本物の認証情報を付けて届け、規則にない宛先は拒否する" width="740">
  </picture>
</p>

## 主な特徴

* 認証情報を持たせない
  - エージェントが持つのは、仮の値だけです。本物の値は、プロキシが通信の途中で付けます。エージェントのトークンも、AWS の認証情報も同じです。
* 通信先を絞る
  - エージェントの区画には、外への経路がありません。プロキシが、規則にある宛先だけを通します。
* 権限を絞る
  - AWS の操作は、プロキシが引き受けたロールでできることに限ります。セッションごとに、届く範囲を分けます。
* 本番環境と開発環境を、使い分ける
  - 本番環境は、読み取りだけのロールで調べます。開発環境は、書き込めるロールで、調査の手順の検証や、デプロイの後の確認に使います。ロールは、AWS CLI のプロファイルで選びます（`aws --profile prod ...`）。
* 使わないときは止まる
  - 待機時間が過ぎると、エージェント自身が EC2 を停止します。指示が届くと、管理の処理が起こします。
* いつでも再開できる
  - 会話とファイルは、ディスクに残ります。停止をまたいで、続きから再開します。
* エージェントを選べる
  - 動かすコーディングエージェントは、Claude Code か Codex です。認証情報は、それぞれの提供元で自分で発行したものを登録します。
* 検査した状態管理
  - 指示の受け渡しと、起動と停止の規則を、モデル検査（TLA+）で確かめています。
* 確認なしで作業させられる
  - 隔離した環境の中なので、エージェントは、確認を求めずにコマンドを実行します。障害の調査のように、外から届いたログや文書を読ませる作業に向きます。

## 使い方

エージェント専用の AWS アカウント、動かすエージェントの認証情報、このリポジトリの複製が要ります。手元には、[AWS CLI v2](https://aws.amazon.com/cli/)、[OpenTofu](https://opentofu.org/)、[gh](https://cli.github.com/)、`jq`、Python 3.11 以上を用意します。[Nix](https://nixos.org/) があれば、`nix develop` でまとめて入ります。

```bash
# エージェントの本物のトークンを、Parameter Store に登録する（入力した文字は表示されない）
$ read -rs TOKEN
$ aws ssm put-parameter --name /agentbox/anthropic-token --type SecureString --value "$TOKEN"
$ unset TOKEN

# マシンイメージを作る（GitHub Actions で、30分ほど）
$ AWS_PROFILE=<名前> bash verify/aws/image.sh <owner>/<repo> --apply

# 土台を作る（ここから、プロキシの費用がかかり始める）
$ AWS_PROFILE=<名前> bash verify/aws/infra.sh --apply

# 指示を入れる
$ AWS_PROFILE=<名前> bash verify/aws/session.sh new "Reply with exactly: OK"
$ AWS_PROFILE=<名前> bash verify/aws/session.sh say "What did I ask you before?"
```

> [!NOTE]
> どのスクリプトも、`--apply` を付けないと、作るものを表示するだけです。先に表示を読んでから、適用してください。隔離の確かめ方と、ほかのアカウントのロールの使い方を含む手順の全体は、[docs/getting-started.md](docs/getting-started.md) にあります。

## 文書

| 文書 | 内容 |
|---|---|
| [docs/getting-started.md](docs/getting-started.md) | 必要なものと、配置から指示を入れるまでの手順 |
| [docs/architecture.md](docs/architecture.md) | AWS の構成図、指示と通信の流れ、部品の一覧、リポジトリの構成 |
| [docs/isolation.md](docs/isolation.md) | 認証情報、AWS の権限、ほかのアカウントのロール、プロキシの記録 |
| [docs/operations.md](docs/operations.md) | 設定の変数、費用、片付け |
| [docs/testing.md](docs/testing.md) | テストと、手元での検証 |
| [docs/status.md](docs/status.md) | 確かめたこと、まだ確かめていないこと、既知の制限 |
| [infra/README.md](infra/README.md) | スクリプトを使わずに、手で配置する手順 |
| [model/README.md](model/README.md) | 状態管理の規則と、モデル検査の結果 |
| [verify/proxy/README.md](verify/proxy/README.md) | 認証情報の差し替えの検証 |
| [verify/awssign/README.md](verify/awssign/README.md) | AWS の署名を付け直す方式の検証 |

## 状況

開発の途中です。本番での利用を想定した品質には、まだ達していません。使う前に、自分の環境の安全上の要件に照らして確認してください。確かめたことと、まだ確かめていないことは、[docs/status.md](docs/status.md) にあります。

費用の概算は、常設のプロキシが月に約26ドル（東京リージョン）で、ほかは Agent Box が動いた時間とディスクの分です。内訳は [docs/operations.md](docs/operations.md) にあります。

## 免責

Agent Box は、Anthropic と OpenAI のどちらとも関係のない、非公式のソフトウェアです。Claude Code と Codex を、それぞれの認証情報で動かします。使う前に、Anthropic と OpenAI の利用規約と利用ポリシーの最新の内容を自分で確認し、自分の使い方がそれに沿っていることを確かめてください。規約に沿って使う責任は、利用者にあります。

## クレジット

次のソフトウェアを使っています。

- [Claude Code](https://claude.com/claude-code)
- [Codex](https://github.com/openai/codex)
- [mitmproxy](https://mitmproxy.org/)
- [NixOS](https://nixos.org/)
- [OpenTofu](https://opentofu.org/)
- [TLA+](https://lamport.azurewebsites.net/tla/tla.html)
- [moto](https://github.com/getmoto/moto)

## 関連

[aws-samples/sample-serverless-ai-sandbox](https://github.com/aws-samples/sample-serverless-ai-sandbox) - 小さな仮想マシンでエージェントを隔離する、AWS のサンプル。設計の比較に使いました。

## ライセンス

[MIT](LICENSE)

---

> GitHub [@motxx](https://github.com/motxx)
