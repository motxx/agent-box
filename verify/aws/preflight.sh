#!/usr/bin/env bash
# 実際の AWS で動作を確かめる前の、下調べ。読み取りだけを行い、何も作らない。
#
# 使い方:
#   aws sso login                       # 必要なら --profile <名前>
#   AWS_PROFILE=<名前> bash verify/aws/preflight.sh
#
# 結果は verify/aws/out/preflight.txt に残る (.gitignore の対象)。
# 認証情報の値と、Parameter Store の値は、出力しない。
set -uo pipefail

cd "$(dirname "$0")"
mkdir -p out
exec > >(tee out/preflight.txt) 2>&1

region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
export AWS_REGION=$region AWS_PAGER=""

run() {
  echo
  echo "## $1"
  shift
  "$@" || echo "(失敗: 終了コード $?)"
}

echo "# 下調べ $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "リージョン: $region"
echo "プロファイル: ${AWS_PROFILE:-(指定なし)}"

run "道具" bash -c 'for c in aws tofu jq python3 nix gh; do printf "%s: " $c; command -v $c || echo "なし"; done; aws --version; tofu version 2>/dev/null | head -n 1; python3 -c "import boto3; print(\"boto3\", boto3.__version__)" 2>&1 | tail -n 1'
run "プロファイルの一覧" aws configure list-profiles
run "いまの身元" aws sts get-caller-identity --output json
run "組織" aws organizations describe-organization --query 'Organization.{Id:Id,Master:MasterAccountId}' --output json
run "GitHub 用の OIDC プロバイダー" aws iam list-open-id-connect-providers --output json
run "agentbox で始まるロール" aws iam list-roles --query "Roles[?starts_with(RoleName,'agentbox')].RoleName" --output json
run "取り込み済みのイメージ" aws ec2 describe-images --owners self --filters "Name=name,Values=agentbox-*" --query 'sort_by(Images,&CreationDate)[].{Id:ImageId,Name:Name,State:State}' --output table
run "トークンの登録 (名前だけ)" aws ssm describe-parameters --parameter-filters "Key=Name,Option=BeginsWith,Values=/agentbox/" --query 'Parameters[].{Name:Name,Type:Type,Modified:LastModifiedDate}' --output json
run "VPC の一覧" aws ec2 describe-vpcs --query 'Vpcs[].{Id:VpcId,Cidr:CidrBlock,Default:IsDefault,Name:Tags[?Key==`Name`]|[0].Value}' --output table
run "agentbox の EC2" aws ec2 describe-instances --filters "Name=tag-key,Values=agentbox:session,Name" "Name=instance-state-name,Values=pending,running,stopping,stopped" --query "Reservations[].Instances[?Tags[?starts_with(Key,'agentbox') || (Key=='Name' && starts_with(Value,'agentbox'))]][].{Id:InstanceId,State:State.Name,Type:InstanceType}" --output table
run "agentbox の待ち行列" aws sqs list-queues --queue-name-prefix agentbox --output json
run "汎用インスタンスの vCPU の上限" aws service-quotas get-service-quota --service-code ec2 --quota-code L-1216C47A --query 'Quota.Value' --output text

echo
echo "# 終わり"
