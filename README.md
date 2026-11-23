# agent-box

エージェントを自由に動かすための、権限を絞った隔離環境です。

いまは開発の初期段階で、事前の検証だけを置いています。

## 考え方

- エージェントは、専用の環境の中で動きます。
- 環境の中には、本物の認証情報を置きません。仮の値だけを置きます。
- 外向きの通信は、プロキシを通ります。プロキシは、仮の値の入ったリクエストだけを、本物の値に差し替えます。
- クラウドの権限は、ロールで絞ります。

## 置いてあるもの

| 場所 | 内容 |
|---|---|
| `agentbox/` | セッションの状態管理。判断の部分は、AWS に直接触りません |
| `proxy/` | プロキシ。宛先の制限と、認証情報の差し替えを行う mitmproxy のアドオン |
| `nix/`、`flake.nix` | プロキシと Agent Box の NixOS の設定。マシンイメージを作る |
| `infra/` | OpenTofu の設定。手順は `infra/README.md` |
| `scripts/` | マシンイメージを作って AWS に取り込むスクリプト |
| `tests/` | 状態管理のテスト。メモリー上の代用品を使い、故障を起こしながら確かめます |
| `verify/runner/` | Claude Code を動かす部分を、本物の Claude Code で確かめる検証 |
| `verify/proxy/` | プロキシを、1回の応答で確かめる検証 |
| `verify/session/` | 対話を続ける形式で確かめる検証 |

## テストの実行

`python3`（3.11 以上）だけで動きます。

AWS に触る部分のテストは、`boto3` と `moto` があるときだけ実行されます。ないときは飛ばされます。

```sh
python3 -m unittest
```

でたらめな順番と故障で動かすテストの回数は、`AGENTBOX_SYSTEM_RUNS` で変えられます。既定は 3000 回です。

## マシンイメージ

EC2 は x86_64 を使います。イメージは、GitHub Actions でビルドします (`.github/workflows/build.yml`)。

手元で作る場合は、Nix と、Linux (x86_64) 用のビルド環境が必要です。イメージの作成は、ビルドの中で仮想マシンを動かすため、KVM が使える環境が要ります。

```sh
nix flake check --no-build --all-systems               # 設定の評価だけを行う
nix build .#packages.x86_64-linux.proxy-image          # プロキシのイメージ
nix build .#packages.x86_64-linux.box-image            # Agent Box のイメージ
```

## 検証の実行

必要なもの: `mitmdump`（mitmproxy）、`claude`（Claude Code）、`python3`。

```sh
claude setup-token   # トークンを発行する。値は画面に出るので、控える
read -rs AGENTBOX_REAL_TOKEN && export AGENTBOX_REAL_TOKEN   # 値を貼って Enter
bash verify/proxy/verify.sh
bash verify/session/verify-session.sh
bash verify/runner/verify-runner.sh
unset AGENTBOX_REAL_TOKEN
```

本物のトークンは、プロキシだけに渡します。Claude Code には、仮の値だけを渡します。
記録には、認証情報の値とリクエストの本文を含めません。
