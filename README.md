# agent-box

エージェントを自由に動かすための、権限を絞った隔離環境です。AWS の上に、OpenTofu と NixOS で作ります。

Claude Code を、手元の端末ではなく、隔離した EC2 の中で動かします。指示を入れると起動し、使わないときは自分で停止します。次の指示で、会話とファイルを残したまま再開します。

> 開発の途中です。AWS を使わない範囲の検証は済んでいます。実際の AWS での確認は、これからです。[状況](#状況) を見てください。

## 何を解決するか

手元の端末でエージェントを動かすと、エージェントは、利用者と同じ認証情報を持ち、どこへでも通信できます。外部のデータに書かれた指示にエージェントが従ってしまうと、認証情報や内部の情報を持ち出される恐れがあります。

Agent Box は、次の3つで、その被害を抑えます。

| 仕組み | 内容 |
|---|---|
| 認証情報を持たせない | エージェントが持つのは仮の値だけ。本物の値は、プロキシが通信の途中で差し替える |
| 通信先を絞る | エージェントの区画には、外への経路がない。プロキシが、許可した宛先だけを通す |
| 権限を絞る | AWS の操作は、決めたロールでできることに限る |

あわせて、人の端末から切り離します。指示は待ち行列で受け取り、使わない間は停止します。

## 全体の構成

```mermaid
flowchart TB
  user(["利用者<br/>手元のコマンド。将来は Slack"])
  anthropic(["Anthropic API"])

  subgraph agent["エージェント専用の AWS アカウント"]
    inbox[["管理の受信箱<br/>SQS FIFO"]]
    patrol["見回り<br/>Lambda、1分ごと"]
    control["管理<br/>Lambda"]
    record[("管理の記録<br/>DynamoDB")]
    queue[["指示の待ち行列<br/>SQS FIFO、セッション別"]]
    outbox[["答えの待ち行列<br/>SQS FIFO"]]
    params[("Parameter Store<br/>本物のトークン")]

    subgraph vpc["VPC"]
      subgraph private["外への経路がない区画"]
        box["Agent Box<br/>EC2、NixOS<br/>Claude Code、仮の値のみ"]
      end
      subgraph public["外に出られる区画"]
        proxy["プロキシ<br/>EC2、NixOS<br/>宛先の制限と差し替え"]
      end
    end
  end

  user -- "① 指示" --> inbox
  patrol -- 見回りの件 --> inbox
  inbox -- "②" --> control
  control -- "③ 番号を記録" --> record
  control -- "③ 番号を付けて送る" --> queue
  control -. "④ 作成、起動" .-> box
  queue -- "⑤ 指示" --> box
  box -- "⑥ すべての通信" --> proxy
  params -- 本物の値 --> proxy
  proxy -- "⑦ 本物の値に差し替え" --> anthropic
  box -- "⑧ 答え" --> outbox
  outbox -- "⑧ 答え" --> user
```

| 番号 | 流れ |
|---|---|
| ① | 利用者が、管理の受信箱に指示を入れる |
| ② | 管理が、受信箱の件を1件ずつ処理する。失敗したら、同じ件を最初からやり直す |
| ③ | 指示に通し番号を付けて、セッションの待ち行列に入れる。その後に、番号を記録する |
| ④ | 受け取られていない指示があれば、Agent Box を作成または起動する。管理は停止しない |
| ⑤ | Agent Box が指示を受け取り、Claude Code に渡す |
| ⑥ | Agent Box から出る通信は、すべてプロキシを通る |
| ⑦ | プロキシが、仮の値を本物の値に差し替えて、許可した宛先に送る |
| ⑧ | 答えを、答えの待ち行列に入れる。利用者が受け取る |

見回りは、起こし忘れを防ぎます。1分ごとに、起こす必要があるかを管理に確かめさせます。

AWS の構成図は、[docs/agent-box-architecture.drawio](docs/agent-box-architecture.drawio) にあります。[draw.io](https://app.diagrams.net/) で開けます。

## 隔離の仕組み

### 認証情報の差し替え

Agent Box の中には、本物の認証情報を置きません。プロキシが通信を復号し、仮の値が入ったリクエストだけを、本物の値に書き換えます。

```mermaid
sequenceDiagram
  autonumber
  participant C as Claude Code<br/>(Agent Box)
  participant P as プロキシ
  participant S as Parameter Store
  participant A as 許可した宛先<br/>(Anthropic API)
  participant X as 許可していない宛先

  Note over P,S: 起動時
  S->>P: 本物のトークン
  Note over C: 持っているのは仮の値だけ

  C->>P: リクエスト（仮の値）
  P->>P: 宛先を確認し、仮の値を本物に差し替える
  P->>A: リクエスト（本物の値）
  A-->>P: 応答
  P-->>C: 応答

  C->>P: 許可していない宛先へのリクエスト
  P--xC: 403 で拒否
  Note over X: 通信は届かない
```

プロキシは、宛先ごとに扱いを変えます。

| 扱い | 動作 | 宛先 |
|---|---|---|
| 差し替え | 復号し、仮の値が入ったリクエストだけ本物の値に置き換える | Anthropic API |
| 復号なし | ホスト名だけ確認して通す | 同じリージョンの AWS の API |
| 拒否 | 接続の開始時に 403 を返す | 規則にないすべての宛先 |

プロキシの証明書は、プロキシが起動時に作ります。公開してよい部分だけを Parameter Store に置き、Agent Box がそれを読んで信頼します。証明書の検証は、無効にしません。

### Agent Box の中

| 利用者 | 動かすもの | できること |
|---|---|---|
| 管理者 | 中継。指示の受け取り、記録簿、眠る判定 | 記録簿の読み書き |
| 権限のない利用者 `agent` | Claude Code | 作業ディレクトリの中の操作。記録簿は読めない |

Claude Code は、確認を求めずにコマンドを実行します。隔離した環境の中で、自由に動かすためです。

### AWS の権限

Agent Box は、エージェント専用のアカウントに置きます。開発環境や本番環境のアカウントには、ロールだけを置き、Agent Box はそこへ切り替えて使います。

```mermaid
flowchart LR
  subgraph agent["エージェント専用のアカウント"]
    box["Agent Box<br/>自分のロール"]
  end
  subgraph dev["開発環境のアカウント"]
    devrole["開発用のロール<br/>読み書き"]
  end
  subgraph prod["本番環境のアカウント"]
    prodrole["調査用のロール<br/>読み取りのみ"]
  end
  box -- 切り替え --> devrole
  box -- 切り替え --> prodrole
```

切り替えられるロールは、`infra/` の変数 `assumable_role_arns` で指定します。ロールの中身は、利用する側で用意します。

## セッションの流れ

```mermaid
sequenceDiagram
  autonumber
  actor U as 利用者
  participant M as 管理
  participant Q as 指示の待ち行列
  participant B as Agent Box
  participant O as 答えの待ち行列

  U->>M: 指示
  M->>Q: 番号を付けて送る
  M->>M: 番号を記録する
  M->>B: 作成、または起動
  Q->>B: 指示
  B->>B: 記録簿に書いてから、待ち行列から消す
  B->>B: Claude Code が作業する
  B->>O: 答え
  O->>U: 答え
  Note over B: 待機時間が過ぎ、待ち行列が空で、<br/>やりかけがなければ、自分で停止する
  U->>M: 次の指示
  M->>B: 起動
  Note over B: 会話とファイルは、ディスクに残っている
```

眠るのは Agent Box 自身で、起こすのは管理と見回りです。この分担と、指示の受け渡しの規則は、モデル検査で確かめています。確かめた性質は次のとおりです。

- 受け付けた指示は、失われない。
- 重複して届いた指示は、2回処理されない。
- 受け付けた指示は、いずれ処理を終える。
- いずれ停止し、停止したままになる。

規則と結果は、[model/README.md](model/README.md) にあります。

## 検証

| 確かめること | 方法 | 場所 |
|---|---|---|
| 状態管理の規則が、性質を満たす | モデル検査 (TLA+) | `model/` |
| 実装が、同じ性質を満たす | でたらめな順番と故障のもとで動かすテスト | `tests/` |
| プロキシと Agent Box が、組み合わさって動く | 本番と同じ設定を仮想マシンで動かす。Claude Code は本物、AWS と Anthropic の API は代用品 | `nix/tests/` |
| 本物の Anthropic の API で動く | 手元で動かす検証 | `verify/` |

上の3つは、GitHub Actions で push のたびに動きます。

仮想マシンのテストでは、次を確かめています。

- プロキシが証明書を置き、Agent Box がそれを読んで信頼する。
- Agent Box には仮の値しかなく、API には本物の値だけが届く。
- 許可していない宛先は、拒否される。
- 指示を入れると、答えが届く。
- Claude Code は権限のない利用者で動き、記録簿を読めない。
- 使わないときは、状態を知らせてから自分で停止する。
- 再起動の後も、会話とファイルが残っている。
- 作業の途中で落ちても、復旧して答える。

## 使い方

### テスト

```sh
python3 -m unittest                                           # 状態管理のテスト
nix build .#checks.x86_64-linux.e2e --print-build-logs        # 仮想マシンでの通しのテスト
```

状態管理のテストは、`python3`（3.11 以上）だけで動きます。AWS に触る部分のテストは、`boto3` と `moto` があるときだけ実行されます。

仮想マシンのテストとマシンイメージの作成には、Linux (x86_64) と KVM が要ります。ふだんは GitHub Actions で動かします。

### AWS への配置

手順は [infra/README.md](infra/README.md) にあります。流れは次のとおりです。

1. 本物のトークンを、Parameter Store に手動で登録する。
2. GitHub Actions が AWS に入るためのロールを作る。
3. GitHub Actions で、マシンイメージを作って取り込む。
4. OpenTofu で、土台を作る。
5. 手元のコマンドで、指示を入れる。

### 手元での検証

本物の Anthropic の API を使う検証です。`mitmdump`（mitmproxy）と `claude`（Claude Code）が要ります。

```sh
claude setup-token                                            # トークンを発行する
read -rs AGENTBOX_REAL_TOKEN && export AGENTBOX_REAL_TOKEN    # 値を貼って Enter
bash verify/proxy/verify.sh
bash verify/session/verify-session.sh
bash verify/runner/verify-runner.sh
unset AGENTBOX_REAL_TOKEN
```

本物のトークンは、プロキシだけに渡します。Claude Code には、仮の値だけを渡します。記録には、認証情報の値とリクエストの本文を含めません。

## リポジトリの構成

| 場所 | 内容 |
|---|---|
| `agentbox/` | セッションの状態管理。判断の部分は、AWS に直接触らない |
| `proxy/` | プロキシ。mitmproxy のアドオン |
| `nix/`、`flake.nix` | プロキシと Agent Box の NixOS の設定 |
| `nix/tests/` | 仮想マシンでの通しのテスト |
| `infra/` | OpenTofu の設定 |
| `scripts/` | マシンイメージを作って AWS に取り込むスクリプト |
| `model/` | 状態管理のモデル (TLA+) |
| `tests/` | 状態管理のテスト |
| `verify/` | 手元で動かす検証 |
| `docs/` | 構成図 |

## 状況

| 段階 | 内容 | 状態 |
|---|---|---|
| 0 | 本物のトークンでの、差し替えの検証 | 完了 |
| 1 | 土台と最小構成。入口は手元のコマンド | 実装済み。AWS を使わない範囲の検証は完了。実際の AWS での確認が残る |
| 2 | Slack を入口にする | 未着手 |
| 3 | GitHub との連携 | 未着手 |
| 4 | 本番環境の調査 | 未着手 |
| 5 | アラートを起点にした自動化 | 未着手 |

### まだ確かめていないこと

実際の AWS がないと確かめられない項目です。

- 権限の絞り込みが効くこと。
- Agent Box の区画から、外に出られないこと。
- EC2 の停止と起動で、ディスクが残ること。
- 取り込んだイメージが、EC2 として起動すること。

### 既知の制限

- Agent Box のロールは、すべてのセッションの待ち行列を読める。自分のセッションに絞れていない。
- 名前解決を経由した持ち出しは、塞いでいない。
- 持ち込まれた AWS の認証情報を使えば、AWS の API を経由して持ち出せる。AWS の API は復号せずに通すため。
- Agent Box の中で Nix の配布元を使うための許可は、まだ入れていない。
- プロキシの記録は、増え続ける。保管の方針は未定。
