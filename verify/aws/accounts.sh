#!/usr/bin/env bash
# 動作確認に使う AWS アカウントを、組織に3つ作る。
#   agentbox            Agent Box の一式を置く
#   agentbox-demo-dev   ダミーのアプリの開発環境
#   agentbox-demo-prod  ダミーのアプリの本番環境
# OU を1つ作ってまとめ、いまログインしている利用者に、いまと同じ権限を割り当てる。
#
# 使い方 (組織の管理アカウントのプロファイルで実行する):
#   AWS_PROFILE=<名前> bash verify/aws/accounts.sh '<名前>+%s@example.com'          # 作るものを表示するだけ
#   AWS_PROFILE=<名前> bash verify/aws/accounts.sh '<名前>+%s@example.com' --apply  # 作成する
#
# 引数はメールアドレスの型。%s がアカウントの名前に置き換わる。
# アカウントは、作ると簡単には消せない。--apply を付けないかぎり、何も作らない。
# すでに同じ名前のアカウントや OU があれば、作らずに使う。
# 結果は verify/aws/out/accounts.txt に残る (.gitignore の対象)。
set -euo pipefail

template=${1:?メールアドレスの型を指定してください。例: 'me+%s@example.com'}
case "$template" in *%s*@*) ;; *) echo "型に %s と @ が要ります" >&2; exit 2 ;; esac
apply=${2:-}
case "$apply" in "" | --apply) ;; *) echo "2つ目の引数は --apply だけです" >&2; exit 2 ;; esac

root=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$root/verify/aws/out"
exec > >(tee "$root/verify/aws/out/accounts.txt") 2>&1
export AWS_PAGER=""

ou_name=${AGENTBOX_OU_NAME:-agentbox}
names=(agentbox agentbox-demo-dev agentbox-demo-prod)

echo "# アカウントの作成 $(date -u +%Y-%m-%dT%H:%M:%SZ)"
identity=$(aws sts get-caller-identity --output json)
account=$(jq -r .Account <<<"$identity")
arn=$(jq -r .Arn <<<"$identity")
master=$(aws organizations describe-organization --query Organization.MasterAccountId --output text)
[ "$account" = "$master" ] || { echo "組織の管理アカウントで実行してください (いま: $account)" >&2; exit 1; }

echo
echo "## いまのアカウントと上限"
aws organizations list-accounts --query 'Accounts[].{Name:Name,Status:Status}' --output table
aws service-quotas list-service-quotas --service-code organizations --region us-east-1 \
  --query 'Quotas[].{Name:QuotaName,Value:Value}' --output table || echo "(上限は読めませんでした)"

echo
echo "## 作るもの"
echo "OU: $ou_name"
for n in "${names[@]}"; do
  # shellcheck disable=SC2059
  printf "アカウント: %-20s %s\n" "$n" "$(printf "$template" "$n")"
done
if [ "$apply" != --apply ]; then
  echo
  echo "表示だけで、何も作っていません。作成するには、同じコマンドの末尾に --apply を付けます"
  exit 0
fi

org_root=$(aws organizations list-roots --query 'Roots[0].Id' --output text)
ou=$(aws organizations list-organizational-units-for-parent --parent-id "$org_root" \
  --query "OrganizationalUnits[?Name=='$ou_name'].Id | [0]" --output text)
if [ "$ou" = None ] || [ -z "$ou" ]; then
  ou=$(aws organizations create-organizational-unit --parent-id "$org_root" --name "$ou_name" \
    --query OrganizationalUnit.Id --output text)
fi
echo "OU: $ou"

ids=()
for n in "${names[@]}"; do
  echo
  echo "## $n"
  id=$(aws organizations list-accounts --query "Accounts[?Name=='$n' && Status=='ACTIVE'].Id | [0]" --output text)
  if [ "$id" = None ] || [ -z "$id" ]; then
    # shellcheck disable=SC2059
    email=$(printf "$template" "$n")
    request=$(aws organizations create-account --email "$email" --account-name "$n" \
      --query CreateAccountStatus.Id --output text)
    while :; do
      status=$(aws organizations describe-create-account-status --create-account-request-id "$request" \
        --query CreateAccountStatus --output json)
      state=$(jq -r .State <<<"$status")
      [ "$state" = IN_PROGRESS ] || break
      sleep 10
    done
    [ "$state" = SUCCEEDED ] || { echo "作成に失敗しました: $(jq -r .FailureReason <<<"$status")" >&2; exit 1; }
    id=$(jq -r .AccountId <<<"$status")
    echo "作成しました: $id"
  else
    echo "すでにあります: $id"
  fi
  parent=$(aws organizations list-parents --child-id "$id" --query 'Parents[0].Id' --output text)
  [ "$parent" = "$ou" ] ||
    aws organizations move-account --account-id "$id" --source-parent-id "$parent" --destination-parent-id "$ou"
  ids+=("$id")
done

echo
echo "## ログインの割り当て"
# いまの身元は arn:aws:sts::<番号>:assumed-role/AWSReservedSSO_<権限の名前>_<乱数>/<利用者>
role=${arn#*assumed-role/}
user=${role#*/}
role=${role%%/*}
case "$role" in
  AWSReservedSSO_*) pset_name=${role#AWSReservedSSO_}; pset_name=${pset_name%_*} ;;
  *) echo "Identity Center でのログインではないため、割り当ては行いません"; pset_name="" ;;
esac

sso_region=${SSO_REGION:-$(awk -F= '/^[[:space:]]*sso_region/ {gsub(/[[:space:]]/, "", $2); print $2; exit}' "${AWS_CONFIG_FILE:-$HOME/.aws/config}" 2>/dev/null || true)}
if [ -n "$pset_name" ] && [ -z "$sso_region" ]; then
  echo "Identity Center のリージョンが分かりません。SSO_REGION を指定して、もう一度実行してください"
  pset_name=""
fi

if [ -n "$pset_name" ]; then
  instance=$(aws sso-admin list-instances --region "$sso_region" --query 'Instances[0]' --output json)
  instance_arn=$(jq -r .InstanceArn <<<"$instance")
  store=$(jq -r .IdentityStoreId <<<"$instance")
  pset=""
  for p in $(aws sso-admin list-permission-sets --region "$sso_region" --instance-arn "$instance_arn" \
    --query 'PermissionSets' --output text); do
    name=$(aws sso-admin describe-permission-set --region "$sso_region" --instance-arn "$instance_arn" \
      --permission-set-arn "$p" --query PermissionSet.Name --output text)
    [ "$name" = "$pset_name" ] && pset=$p && break
  done
  principal=$(aws identitystore list-users --region "$sso_region" --identity-store-id "$store" \
    --filters "AttributePath=UserName,AttributeValue=$user" --query 'Users[0].UserId' --output text)
  if [ -z "$pset" ] || [ "$principal" = None ] || [ -z "$principal" ]; then
    echo "権限 ($pset_name) か利用者 ($user) が見つかりません。割り当ては、コンソールで行ってください"
  else
    echo "利用者 $user に、権限 $pset_name を割り当てます"
    for id in "${ids[@]}"; do
      aws sso-admin create-account-assignment --region "$sso_region" --instance-arn "$instance_arn" \
        --target-id "$id" --target-type AWS_ACCOUNT --permission-set-arn "$pset" \
        --principal-type USER --principal-id "$principal" \
        --query 'AccountAssignmentCreationStatus.Status' --output text
    done
  fi
fi

echo
echo "## ~/.aws/config に足す設定"
session=$(aws configure get sso_session 2>/dev/null || true)
start_url=$(aws configure get sso_start_url 2>/dev/null || true)
region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
for i in "${!names[@]}"; do
  echo
  echo "[profile ${names[$i]}]"
  if [ -n "$session" ]; then
    echo "sso_session = $session"
  else
    echo "sso_start_url = ${start_url:-<ポータルのURL>}"
    echo "sso_region = ${sso_region:-<Identity Center のリージョン>}"
  fi
  echo "sso_account_id = ${ids[$i]}"
  echo "sso_role_name = ${pset_name:-<権限の名前>}"
  echo "region = $region"
done

echo
echo "# 終わり"
