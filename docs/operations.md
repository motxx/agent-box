# 設定、費用、片付け

## 設定

`infra/` の変数で変えます。イメージの作り直しは要りません。

| 変数 | 既定 | 内容 |
|---|---|---|
| `box_runner` | `claude` | Agent Box で動かすエージェント。`claude` か `codex`。変えた後に作るセッションから効く |
| `codex_token_parameter_name` | `/agentbox/codex-token` | Codex のアクセストークンを置く Parameter Store の名前 |
| `box_idle_seconds` | 900 | Agent Box が、指示のないまま自分で停止するまでの秒数 |
| `box_instance_type` | `t3.medium` | Agent Box の EC2 の種類 |
| `box_volume_gb` | 30 | Agent Box のディスクの大きさ |
| `proxy_instance_type` | `t3.small` | プロキシの EC2 の種類 |
| `aws_roles` | なし | Agent Box から使えるロール。別名、ロール、使えるサービス、使える S3 のバケット |
| `aws_extra_services` | なし | ロールで使えるサービスに足すもの。署名上のサービス名から、同じリージョンの API のホスト名への対応 |
| `presets` | なし | 定型。名前から、使えるロールの別名の一覧への対応 |
| `default_preset` | なし | 定型を指定しないセッションに使う定型 |
| `proxy_extra_destinations` | なし | プロキシの規則に足す宛先。形は `proxy/agentbox_proxy.py` の先頭を参照 |
| `patrol_enabled` | 有効 | 見回りを定期的に動かすか |

## Codex のアクセストークンを入れ替える

Codex のアクセストークンには期限があります（発行時に選びます。7日から90日ほど）。期限が切れると、Codex の指示はエラーの答えを返します。期限の前に、次の順番で入れ替えます。

1. 提供元の管理画面で、新しいアクセストークンを発行する。
2. Parameter Store の値を上書きする。

   ```sh
   read -rs TOKEN
   aws ssm put-parameter --name /agentbox/codex-token --type SecureString --value "$TOKEN" --overwrite
   unset TOKEN
   ```

3. プロキシを再起動する。プロキシは、トークンを最初に使うときに読み、その後はメモリーに持ち続けるためです。再起動の間は、Agent Box の通信が止まります。

   ```sh
   aws ec2 reboot-instances --instance-ids "$(aws ec2 describe-instances \
     --filters Name=tag:Name,Values=agentbox-proxy Name=instance-state-name,Values=running \
     --query 'Reservations[].Instances[].InstanceId' --output text)"
   ```

4. 管理画面で、古いアクセストークンを取り消す。

Agent Box の側は、何も変えません。Agent Box が持つのは仮の値で、トークンを入れ替えても変わりません。

## 費用

概算です。リージョンと使い方で変わります。

- **常設**：プロキシの EC2 と、そのディスク、固定のアドレス。東京リージョンで、月に約26ドル。
- **セッションごと**：Agent Box が動いている間の EC2 の料金。停止している間は、ディスクの料金だけがかかります（30GB で月に約3ドル）。
- **そのほか**：待ち行列、関数、データベースは、少ない利用では、ほぼかかりません。VPC エンドポイントと NAT ゲートウェイは、使いません。

使い終えたセッションは、[消してください](#セッションを消す)。残すと、ディスクの料金がたまります。自動では消えません。

## セッションを消す

```sh
agentbox delete -s <セッション>
```

`agentbox` は、`nix develop` のシェルに入っています。シェルに入らずに実行するときは、`nix run .#agentbox -- delete -s <セッション>` を使います。

管理が、Agent Box の EC2 とそのディスク、指示の待ち行列、管理の記録を消します。会話とファイルは残りません。処理の途中の指示も、捨てられます。

EC2 が消えるのを待ってから残りを消すので、終わるまでに数分かかります。続きは、見回りが進めます。見回りを止めている場合（`patrol_enabled`）は、終わりません。

消した後に、同じ名前のセッションへ指示を送ると、新しいセッションが始まります。消している途中に送った指示は、消し終わるまで待たされます。待ちは、長いと10分を超えます。

## 片付け

セッションごとの EC2 と待ち行列は、管理の処理が作ったものです。`tofu destroy` では消えません。先に、すべてのセッションを [消します](#セッションを消す)。

手で消す場合は、次の順番にします。

1. 管理の記録（DynamoDB の表 `agentbox-sessions`）から、セッションの項目を消す。
2. 名前が `agentbox-s-` で始まる待ち行列を消す。
3. `agentbox:session` の目印が付いた EC2 を終了する。

EC2 だけを先に終了すると、見回りが、記録に残ったセッションの EC2 を作り直そうとします。`verify/aws/infra.sh` は、古いイメージで作られたセッションがあると、片付けのコマンドをこの順番で表示します。

その後に、土台を消します。

```sh
cd infra
tofu destroy
```

取り込んだマシンイメージと、そのスナップショット、Parameter Store のトークンは、別に消します。ほかのアカウントに置いたロールも、置いた側で消します。

[← README に戻る](../README.md)
