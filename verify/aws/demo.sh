#!/usr/bin/env bash
# 確認用の、ダミーの開発環境と本番環境を作る。それぞれのアカウントに、小さなリソースと、
# Agent Box から使うロールを置く (verify/aws/demo/)。
#
# 使い方:
#   AWS_PROFILE=<名前> bash verify/aws/demo.sh          # 作るものを表示するだけ
#   AWS_PROFILE=<名前> bash verify/aws/demo.sh --apply  # 作成する
#
# AWS_PROFILE は、Agent Box を置いたアカウントのもの。先に infra.sh --apply を済ませておく。
# 開発環境と本番環境のアカウントのプロファイルは、環境変数で指定する。
#   AGENTBOX_DEV_PROFILE   既定は agentbox-demo-dev
#   AGENTBOX_PROD_PROFILE  既定は agentbox-demo-prod
#
# 作成すると、infra/demo.auto.tfvars.json に、ロールと定型の設定を書き出す (.gitignore の対象)。
# その後に infra.sh --apply を実行すると、プロキシの規則に反映される。
# 費用は、ほぼかからない (S3 の小さなファイル、空の ECS のクラスターと ECR のリポジトリ、ログ)。
# 結果は verify/aws/out/demo.txt に残る (.gitignore の対象)。
set -euo pipefail

apply=${1:-}
case "$apply" in "" | --apply) ;; *) echo "引数は --apply だけです" >&2; exit 2 ;; esac
root=$(cd "$(dirname "$0")/../.." && pwd)
out="$root/verify/aws/out"
mkdir -p "$out"
exec > >(tee "$out/demo.txt") 2>&1

region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
export AWS_REGION=$region AWS_PAGER=""
name=${AGENTBOX_NAME:-agentbox}
dev=${AGENTBOX_DEV_PROFILE:-agentbox-demo-dev}
prod=${AGENTBOX_PROD_PROFILE:-agentbox-demo-prod}

if command -v tofu >/dev/null; then
  tofu() { command tofu "$@"; }
else
  tofu() { nix shell --inputs-from "$root" nixpkgs#opentofu -c tofu "$@"; }
fi

echo "# ダミーの環境 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
box_account=$(aws sts get-caller-identity --query Account --output text)
dev_account=$(aws sts get-caller-identity --profile "$dev" --query Account --output text)
prod_account=$(aws sts get-caller-identity --profile "$prod" --query Account --output text)
echo "Agent Box のアカウント: $box_account"
echo "開発環境のアカウント: $dev_account (プロファイル $dev)"
echo "本番環境のアカウント: $prod_account (プロファイル $prod)"
if [ "$dev_account" = "$box_account" ] || [ "$prod_account" = "$box_account" ] || [ "$dev_account" = "$prod_account" ]; then
  echo "3つのアカウントが、別々になっていません" >&2
  exit 1
fi

proxy_role=$(cd "$root/infra" && tofu output -raw proxy_role_arn)
proxy_ip=$(cd "$root/infra" && tofu output -raw proxy_public_ip)
echo "プロキシのロール: $proxy_role"
echo "プロキシの固定のアドレス: $proxy_ip"

cd "$root/verify/aws/demo"
variables=(-var "region=$region" -var "name=$name" -var "dev_profile=$dev" -var "prod_profile=$prod"
  -var "proxy_role_arn=$proxy_role" -var "proxy_public_ip=$proxy_ip")
tofu init -input=false >/dev/null

if [ "$apply" != --apply ]; then
  tofu plan -input=false "${variables[@]}"
  echo
  echo "表示だけで、何も作っていません。作成するには、同じコマンドの末尾に --apply を付けます"
  exit 0
fi

tofu apply -input=false -auto-approve "${variables[@]}"
tofu output -json infra_variables > "$root/infra/demo.auto.tfvars.json"
tofu output -json resources > "$out/demo.json"

echo
echo "## 読み取りの確認に使うデータを入れる"
now=$(($(date +%s) * 1000))
for environment in dev prod; do
  profile=$dev
  [ "$environment" = dev ] || profile=$prod
  group=$(jq -r ".$environment.log_group" "$out/demo.json")
  namespace=$(jq -r ".$environment.namespace" "$out/demo.json")
  aws logs create-log-stream --profile "$profile" --log-group-name "$group" --log-stream-name seed 2>/dev/null || true
  aws logs put-log-events --profile "$profile" --log-group-name "$group" --log-stream-name seed \
    --log-events "timestamp=$now,message=ERROR seeded message from $environment" >/dev/null
  aws cloudwatch put-metric-data --profile "$profile" --namespace "$namespace" --metric-name Seed --value 1
  echo "$environment: ログとメトリクスを入れました"
done

echo
echo "## 作ったもの"
jq . "$out/demo.json"
echo
echo "次に、infra.sh --apply を実行すると、プロキシの規則に反映されます"
echo
echo "# 終わり"
