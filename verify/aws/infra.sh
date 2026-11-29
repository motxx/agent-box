#!/usr/bin/env bash
# infra/README.md の手順4と5。土台 (ネットワーク、プロキシ、待ち行列、管理と見回り) を作る。
#
# 使い方:
#   AWS_PROFILE=<名前> bash verify/aws/infra.sh          # 作るものを表示するだけ
#   AWS_PROFILE=<名前> bash verify/aws/infra.sh --apply  # 作成する
#
# イメージは、取り込み済みのもののうち、いちばん新しいものを使う。
# 適用すると、プロキシの EC2 (常設) などの費用がかかり始める。
# 結果は verify/aws/out/infra.txt に残る (.gitignore の対象)。
set -euo pipefail

apply=${1:-}
case "$apply" in "" | --apply) ;; *) echo "引数は --apply だけです" >&2; exit 2 ;; esac
root=$(cd "$(dirname "$0")/../.." && pwd)
out="$root/verify/aws/out"
mkdir -p "$out"
exec > >(tee "$out/infra.txt") 2>&1

region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
export AWS_REGION=$region AWS_PAGER=""
name=${AGENTBOX_NAME:-agentbox}

if command -v tofu >/dev/null; then
  tofu() { command tofu "$@"; }
else
  tofu() { nix shell --inputs-from "$root" nixpkgs#opentofu -c tofu "$@"; }
fi

latest_image() {
  aws ec2 describe-images --owners self \
    --filters "Name=name,Values=agentbox-$1-*" "Name=state,Values=available" \
    --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text
}

echo "# 土台の適用 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "アカウント: $(aws sts get-caller-identity --query Account --output text)"
echo "リージョン: $region"
proxy_ami=$(latest_image proxy)
box_ami=$(latest_image box)
echo "プロキシのイメージ: $proxy_ami"
echo "Agent Box のイメージ: $box_ami"
case "$proxy_ami$box_ami" in *None*) echo "イメージが足りません。先に image.sh を実行してください" >&2; exit 1 ;; esac

token=$(aws ssm describe-parameters --parameter-filters "Key=Name,Values=/$name/anthropic-token" \
  --query 'Parameters[0].Type' --output text)
[ "$token" = SecureString ] || { echo "トークンが登録されていません: /$name/anthropic-token" >&2; exit 1; }
echo "トークンの登録: あり"

cd "$root/infra"
cat > local.auto.tfvars <<TFVARS
region       = "$region"
proxy_ami_id = "$proxy_ami"
box_ami_id   = "$box_ami"
TFVARS
if [ -f demo.auto.tfvars.json ]; then
  echo "ほかのアカウントのロール: $(jq -r '.aws_roles | keys | join(", ")' demo.auto.tfvars.json) (demo.auto.tfvars.json から)"
fi

echo
echo "## OpenTofu"
tofu init -input=false
if [ "$apply" != --apply ]; then
  tofu plan -input=false
  echo
  echo "表示だけで、何も作っていません。作成するには、同じコマンドの末尾に --apply を付けます"
  exit 0
fi
proxy_filter=(--filters "Name=tag:Name,Values=$name-proxy" "Name=instance-state-name,Values=pending,running")
proxy_before=$(aws ec2 describe-instances "${proxy_filter[@]}" \
  --query 'Reservations[0].Instances[0].InstanceId' --output text 2>/dev/null || echo None)
tofu apply -input=false -auto-approve
tofu output -raw cli_env > "$out/cli_env"

echo
echo "## プロキシの起動"
proxy=$(aws ec2 describe-instances "${proxy_filter[@]}" \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)
echo "プロキシ: $proxy (外に出るときのアドレス: $(tofu output -raw proxy_public_ip))"
[ "$proxy" = "$proxy_before" ] || echo "プロキシを作り直しました (前: $proxy_before)"
# プロキシの中の様子は、外から見えない。EC2 として起動し終えたことだけを確かめる。
# プロキシが働いているかは、session.sh と deny.sh で確かめる。
if aws ec2 wait instance-status-ok --instance-ids "$proxy"; then
  echo "プロキシの EC2 が起動しました"
else
  echo "プロキシの EC2 が、起動し終えません。起動の記録の末尾:"
  aws ec2 get-console-output --instance-id "$proxy" --latest --query Output --output text | tail -n 60 || true
fi

# 古いイメージから作った Agent Box は、新しいプロキシでは動かない。
# EC2 を終了するだけだと、見回りが、記録に残ったセッションの EC2 を作り直す。
# 先に、管理の記録と待ち行列を消す。
stale=$(aws ec2 describe-instances \
  --filters "Name=tag-key,Values=agentbox:session" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
  --query "Reservations[].Instances[?ImageId!='$box_ami'].[InstanceId,Tags[?Key=='agentbox:session']|[0].Value]" --output text)
if [ -n "$stale" ]; then
  account=$(aws sts get-caller-identity --query Account --output text)
  echo
  echo "## 古いイメージの Agent Box"
  echo "次のセッションの EC2 は、いまのイメージより前のものです。会話とファイルは引き継げません。"
  echo "片付けるには、次を上から順に実行します (記録、待ち行列、EC2 とそのディスクが消えます):"
  while read -r instance session; do
    echo "  aws dynamodb delete-item --table-name $name-sessions --key '{\"session\":{\"S\":\"$session\"}}'"
    echo "  aws sqs delete-queue --queue-url https://sqs.$region.amazonaws.com/$account/$name-s-$session.fifo"
    echo "  aws ec2 terminate-instances --instance-ids $instance"
  done <<<"$stale"
fi

echo
echo "# 終わり"
