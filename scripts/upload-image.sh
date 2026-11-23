#!/usr/bin/env bash
# マシンイメージを作り、AWS に取り込みます。最後に、イメージの識別子 (ami-...) を表示します。
#
# 使い方:
#   bash scripts/upload-image.sh proxy
#   bash scripts/upload-image.sh box
#
# ふだんは、GitHub Actions から実行します (.github/workflows/image.yml)。
#
# 必要なもの:
#   - Nix と、Linux (x86_64) 用のビルド環境。仮想マシンを動かせること (KVM)
#   - AWS CLI と jq。AWS の認証情報と、リージョン (AWS_REGION) の設定
#
# 取り込みには coldsnap を使います。ディスクのイメージを、EBS のスナップショットとして
# 直接書き込みます。S3 のバケットや、取り込み用のロールは要りません。
set -euo pipefail

kind=${1:?proxy か box を指定してください}
case "$kind" in proxy | box) ;; *) echo "proxy か box を指定してください" >&2; exit 2 ;; esac

cd "$(dirname "$0")/.."
link="result-$kind"
nix build ".#packages.x86_64-linux.$kind-image" --out-link "$link"

info="$link/nix-support/image-info.json"
file=""
boot_mode="uefi"
if [ -f "$info" ]; then
  file=$(jq -r '.disks.root.file // .file // empty' "$info")
  boot_mode=$(jq -r '.boot_mode // "uefi"' "$info")
fi
if [ -z "$file" ]; then
  file=$(find -L "$link" -maxdepth 1 \( -name '*.vhd' -o -name '*.raw' -o -name '*.img' \) | head -n 1)
fi
[ -n "$file" ] && [ -f "$file" ] || { echo "ディスクのイメージが見つかりません: $link" >&2; exit 1; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
raw="$work/image.raw"
echo "ディスクのイメージを変換しています: $file" >&2
nix shell --inputs-from . nixpkgs#qemu-utils -c qemu-img convert -O raw "$file" "$raw"

echo "スナップショットとして書き込んでいます。数分かかります" >&2
snapshot=$(nix shell --inputs-from . nixpkgs#coldsnap -c coldsnap upload --wait "$raw")
echo "スナップショット: $snapshot" >&2

ami=$(aws ec2 register-image \
  --name "agentbox-$kind-$(date +%Y%m%d-%H%M%S)" \
  --architecture x86_64 \
  --virtualization-type hvm \
  --ena-support \
  --boot-mode "$boot_mode" \
  --imds-support v2.0 \
  --root-device-name /dev/xvda \
  --block-device-mappings "DeviceName=/dev/xvda,Ebs={SnapshotId=$snapshot,VolumeType=gp3}" \
  --query ImageId --output text)

echo "$ami"
