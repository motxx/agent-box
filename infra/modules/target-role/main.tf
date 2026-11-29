# Agent Box から使うロールを、相手のアカウントに置く。
#
# このロールを引き受けられるのは、Agent Box のプロキシだけ。Agent Box 自身は、このロールの
# 認証情報を受け取らない。プロキシが、このロールで署名した要求を、AWS に送る。
#
# 使えるのは、プロキシの固定のアドレスからだけ。認証情報がプロキシの外に出ても、使えない。

terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 5.0"
    }
  }
}

variable "name" {
  description = "ロールの名前"
  type        = string
}

variable "proxy_role_arn" {
  description = "Agent Box のプロキシのロール (infra の出力 proxy_role_arn)"
  type        = string
}

variable "proxy_public_ip" {
  description = "Agent Box のプロキシが外に出るときのアドレス (infra の出力 proxy_public_ip)"
  type        = string
}

variable "policy_json" {
  description = "このロールに許す操作。IAM のポリシーの JSON"
  type        = string
}

locals {
  proxy_cidr = "${var.proxy_public_ip}/32"
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [var.proxy_role_arn]
    }
    condition {
      test     = "IpAddress"
      variable = "aws:SourceIp"
      values   = [local.proxy_cidr]
    }
  }
}

# プロキシの外から来た要求は、すべて拒否する。
# AWS のサービスが、このロールの代わりに別のサービスを呼ぶ場合 (暗号化の鍵の利用など) は、除く。
data "aws_iam_policy_document" "only_from_proxy" {
  statement {
    sid       = "OnlyFromTheProxy"
    effect    = "Deny"
    actions   = ["*"]
    resources = ["*"]
    condition {
      test     = "NotIpAddress"
      variable = "aws:SourceIp"
      values   = [local.proxy_cidr]
    }
    condition {
      test     = "Bool"
      variable = "aws:ViaAWSService"
      values   = ["false"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = var.name
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy" "allowed" {
  name   = "allowed"
  role   = aws_iam_role.this.id
  policy = var.policy_json
}

resource "aws_iam_role_policy" "only_from_proxy" {
  name   = "only-from-proxy"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.only_from_proxy.json
}

output "arn" {
  description = "infra の変数 aws_roles に書く値"
  value       = aws_iam_role.this.arn
}
