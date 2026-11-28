#!/usr/bin/env bash
# infra/README.md の手順2と3。GitHub Actions が AWS に入るためのロールを作り、
# リポジトリの Secrets と変数を設定し、マシンイメージの取り込み (image) を実行する。
#
# 使い方:
#   AWS_PROFILE=<名前> bash verify/aws/image.sh <owner/repo>          # 作るものを表示するだけ
#   AWS_PROFILE=<名前> bash verify/aws/image.sh <owner/repo> --apply  # 作成して、image を実行する
#
# 片方だけ作り直すときは、IMAGE_TARGET=proxy か IMAGE_TARGET=box を付ける。
#
# <owner/repo> は、image のワークフローを動かすリポジトリ。ここに書いたリポジトリの
# 既定のブランチのワークフローだけが、AWS のアカウントに入れるようになる。
#
# 作るもの: OIDC プロバイダー (なければ)、ロール1つ、スナップショット2つ、イメージ2つ。
# --apply を付けないかぎり、何も作らない。
# 結果は verify/aws/out/image.txt に残る (.gitignore の対象)。
set -euo pipefail

repo=${1:?image のワークフローを動かすリポジトリを owner/repo の形で指定してください}
apply=${2:-}
case "$apply" in "" | --apply) ;; *) echo "2つ目の引数は --apply だけです" >&2; exit 2 ;; esac
root=$(cd "$(dirname "$0")/../.." && pwd)
mkdir -p "$root/verify/aws/out"
exec > >(tee "$root/verify/aws/out/image.txt") 2>&1

region=${AWS_REGION:-$(aws configure get region 2>/dev/null || true)}
region=${region:-ap-northeast-1}
export AWS_REGION=$region AWS_PAGER=""

if command -v tofu >/dev/null; then
  tofu() { command tofu "$@"; }
else
  tofu() { nix shell --inputs-from "$root" nixpkgs#opentofu -c tofu "$@"; }
fi

echo "# イメージの取り込み $(date -u +%Y-%m-%dT%H:%M:%SZ)"
account=$(aws sts get-caller-identity --query Account --output text)
branch=$(gh repo view "$repo" --json defaultBranchRef --jq .defaultBranchRef.name)
echo "アカウント: $account"
echo "リージョン: $region"
echo "リポジトリ: $repo (ブランチ $branch)"

gh api "repos/$repo/contents/.github/workflows/image.yml?ref=$branch" --jq .path >/dev/null ||
  { echo "$repo の $branch に .github/workflows/image.yml がありません" >&2; exit 1; }

# 新しいリポジトリでは、トークンの主体に、持ち主とリポジトリの番号が入る。GitHub に聞いて合わせる。
prefix=$(gh api "repos/$repo/actions/oidc/customization/sub" --jq '.sub_claim_prefix // empty' || true)
prefix=${prefix:-repo:$repo}
echo "主体の先頭: $prefix"

cd "$root/infra/github-oidc"
tofu init -input=false >/dev/null

# OIDC プロバイダーは、アカウントに1つだけ。この設定で作ったものなら、そのまま管理を続ける。
# ほかの手段で作られたものがあれば、作らずにそれを使う。
if tofu state list 2>/dev/null | grep -q '^aws_iam_openid_connect_provider\.github'; then
  create=true
else
  providers=$(aws iam list-open-id-connect-providers --query 'OpenIDConnectProviderList[].Arn' --output text)
  create=true
  case "$providers" in *token.actions.githubusercontent.com*) create=false ;; esac
fi
echo "OIDC プロバイダーを、この設定で管理する: $create"

cat > local.auto.tfvars <<TFVARS
region               = "$region"
github_repository    = "$repo"
github_branch        = "$branch"
github_subject_prefix = "$prefix"
create_oidc_provider = $create
TFVARS

echo
echo "## ロールの作成"
tofu init -input=false
if [ "$apply" != --apply ]; then
  tofu plan -input=false
  echo
  echo "表示だけで、何も作っていません。作成して image を実行するには、同じコマンドの末尾に --apply を付けます"
  exit 0
fi
tofu apply -input=false -auto-approve
role=$(tofu output -raw role_arn)

echo
echo "## リポジトリの設定"
# ロールの値は AWS のアカウント番号を含む。実行の記録に出ないよう、変数ではなく Secrets に置く。
gh secret set AWS_ROLE_ARN --repo "$repo" --body "$role"
gh variable delete AWS_ROLE_ARN --repo "$repo" 2>/dev/null || true
gh variable set AWS_REGION --repo "$repo" --body "$region"
gh secret list --repo "$repo"
gh variable list --repo "$repo"

echo
echo "## image の実行"
before=$(gh run list --repo "$repo" --workflow image --limit 1 --json databaseId --jq '.[0].databaseId // 0')
gh workflow run image --repo "$repo" --ref "$branch" -f "target=${IMAGE_TARGET:-both}"
run=$before
for _ in $(seq 30); do
  sleep 4
  run=$(gh run list --repo "$repo" --workflow image --limit 1 --json databaseId --jq '.[0].databaseId // 0')
  [ "$run" != "$before" ] && break
done
[ "$run" != "$before" ] || { echo "実行が見つかりません。GitHub の Actions の画面を確かめてください" >&2; exit 1; }
gh run watch "$run" --repo "$repo" --interval 30 --exit-status || echo "(ワークフローが失敗したか、監視が途中で切れました。下の結果で確かめてください)"
gh run view "$run" --repo "$repo" --json conclusion,url,jobs --jq '{conclusion, url, jobs: [.jobs[] | {name, conclusion}]}'
gh run view "$run" --repo "$repo" --log-failed 2>/dev/null | tail -n 80 || true

echo
echo "## 取り込み済みのイメージ"
aws ec2 describe-images --owners self --filters "Name=name,Values=agentbox-*" \
  --query 'sort_by(Images,&CreationDate)[].{Id:ImageId,Name:Name,State:State}' --output table

echo
echo "# 終わり"
