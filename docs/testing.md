# テスト

```sh
nix build .#checks.x86_64-linux.unit-tests --print-build-logs # 状態管理とプロキシのテスト
nix build .#checks.x86_64-linux.e2e --print-build-logs        # 仮想マシンでの通しのテスト
```

状態管理とプロキシのテストは、Mac (Apple シリコン) でも動きます。`x86_64-linux` を `aarch64-darwin` に読み替えます。テストを直しながら繰り返し動かすときは、`nix develop` で開発用のシェルに入り、`python3 -m unittest` を実行します。このシェルには、`boto3`、`moto`、`mitmproxy` が、プロキシのイメージと同じ版で入っています。仮想マシンのテストとマシンイメージの作成には、Linux (x86_64) と KVM が要ります。ふだんは GitHub Actions で動かします。

| 確かめること | 方法 | 場所 |
|---|---|---|
| 状態管理の規則が、性質を満たす | モデル検査 (TLA+) | `model/` |
| 実装が、同じ性質を満たす | でたらめな順番と故障のもとで動かすテスト | `tests/` |
| プロキシが、署名を付け直し、扱えない要求を通さない | プロキシの処理のテストと、プロキシを実際に起動するテスト。AWS は代用品 | `tests/` |
| プロキシと Agent Box が、組み合わさって動く | 本番と同じ設定を仮想マシンで動かす。Claude Code は本物、AWS と Anthropic の API は代用品。Codex は、まだ含まない | `nix/tests/` |
| 本物の Anthropic の API で動く | 手元で動かす検証 | `verify/proxy/`、`verify/session/`、`verify/runner/` |
| 実際の AWS で動き、隔離が効く | 手元の端末から実行するスクリプト | `verify/aws/` |

上の4つは、GitHub Actions で push のたびに動きます。

## 手元での検証

本物の Anthropic の API を使う検証です。`mitmdump`（mitmproxy）と `claude`（Claude Code）が要ります。どちらも、`nix develop` のシェルに入っています。

```sh
claude setup-token                                            # トークンを発行する
read -rs AGENTBOX_REAL_TOKEN && export AGENTBOX_REAL_TOKEN    # 値を貼って Enter
bash verify/proxy/verify.sh
bash verify/session/verify-session.sh
bash verify/runner/verify-runner.sh
unset AGENTBOX_REAL_TOKEN
```

本物のトークンは、プロキシだけに渡します。Claude Code には、仮の値だけを渡します。

Codex も、同じように確かめます。`codex` も `nix develop` のシェルに入っています。アクセストークンは、ChatGPT のワークスペースの管理画面で発行します。

```sh
read -rs AGENTBOX_REAL_CODEX_TOKEN && export AGENTBOX_REAL_CODEX_TOKEN    # 値を貼って Enter
bash verify/proxy/verify-codex.sh
AGENTBOX_PARALLEL=2 bash verify/proxy/verify-codex.sh    # 2つを同時に動かす
unset AGENTBOX_REAL_CODEX_TOKEN
```

`AGENTBOX_PARALLEL` は、1本のトークンを複数の Agent Box から同時に使えるかを確かめるためのものです。

[← README に戻る](../README.md)
