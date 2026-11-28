# GitHub Actions が、マシンイメージを AWS に取り込むためのロール。
#
# 長期の鍵は使わない。GitHub が発行する短期のトークンで、このロールに入る。
# 入れるのは、指定したリポジトリの、指定したブランチのワークフローだけ。

terraform {
  required_version = ">= 1.8"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.region
}

variable "region" {
  description = "イメージを取り込むリージョン"
  type        = string
}

variable "name" {
  description = "リソースの名前の先頭に付ける文字列"
  type        = string
  default     = "agentbox"
}

variable "github_repository" {
  description = "ワークフローを動かすリポジトリ。owner/repo の形"
  type        = string
}

variable "github_branch" {
  description = "ロールに入れるブランチ"
  type        = string
  default     = "master"
}

variable "github_subject_prefix" {
  description = <<-EOT
    GitHub が発行するトークンの、主体 (sub) の先頭部分。2026年7月15日より後に作ったリポジトリでは、
    持ち主とリポジトリの番号を含む形 (repo:owner@123/repo@456) になる。次のコマンドで確かめられる。
      gh api repos/<owner>/<repo>/actions/oidc/customization/sub --jq .sub_claim_prefix
    指定しない場合は、名前だけの形 (repo:owner/repo) を使う。
  EOT
  type        = string
  default     = null
}

variable "create_oidc_provider" {
  description = "GitHub 用の OIDC プロバイダーを作るか。アカウントにすでにある場合は false にする"
  type        = bool
  default     = true
}

data "aws_caller_identity" "current" {}

locals {
  oidc_host = "token.actions.githubusercontent.com"
  oidc_arn  = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:oidc-provider/${local.oidc_host}"
  subject   = "${coalesce(var.github_subject_prefix, "repo:${var.github_repository}")}:ref:refs/heads/${var.github_branch}"
}

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.create_oidc_provider ? 1 : 0
  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.oidc_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = [local.subject]
    }
  }
}

data "aws_iam_policy_document" "image_upload" {
  # ディスクのイメージを、スナップショットとして書き込む。
  statement {
    sid       = "WriteSnapshots"
    actions   = ["ebs:StartSnapshot", "ebs:PutSnapshotBlock", "ebs:CompleteSnapshot"]
    resources = ["arn:aws:ec2:${var.region}::snapshot/*"]
  }

  statement {
    sid       = "Describe"
    actions   = ["ec2:DescribeSnapshots", "ec2:DescribeImages"]
    resources = ["*"]
  }

  # スナップショットを、マシンイメージとして登録する。
  statement {
    sid     = "RegisterImages"
    actions = ["ec2:RegisterImage"]
    resources = [
      "arn:aws:ec2:${var.region}::image/*",
      "arn:aws:ec2:${var.region}::snapshot/*",
    ]
  }
}

resource "aws_iam_role" "image_upload" {
  name               = "${var.name}-image-upload"
  assume_role_policy = data.aws_iam_policy_document.assume.json

  depends_on = [aws_iam_openid_connect_provider.github]
}

resource "aws_iam_role_policy" "image_upload" {
  name   = "image-upload"
  role   = aws_iam_role.image_upload.id
  policy = data.aws_iam_policy_document.image_upload.json
}

output "role_arn" {
  description = "GitHub のリポジトリの変数 AWS_ROLE_ARN に設定する値"
  value       = aws_iam_role.image_upload.arn
}
