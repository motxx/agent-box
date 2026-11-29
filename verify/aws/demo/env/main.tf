# ダミーの環境1つ分。

terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "environment" { type = string }
variable "name" { type = string }
variable "region" { type = string }
variable "writable" { type = bool }
variable "proxy_role_arn" { type = string }
variable "proxy_public_ip" { type = string }

data "aws_caller_identity" "current" {}

locals {
  account   = data.aws_caller_identity.current.account_id
  prefix    = "${var.name}-demo-${var.environment}"
  log_group = "/${var.name}-demo/${var.environment}/app"
  namespace = "${var.name}-demo/${var.environment}"

  log_group_arn = "arn:aws:logs:${var.region}:${local.account}:log-group:${local.log_group}"
  cluster_arn   = "arn:aws:ecs:${var.region}:${local.account}:cluster/${local.prefix}"
  table_arn     = "arn:aws:dynamodb:${var.region}:${local.account}:table/${local.prefix}"

  # 読み取り。本番環境のロールに許すのは、これだけ。必要な操作を、1つずつ並べる。
  read = [
    {
      Sid      = "FindLogGroups"
      Effect   = "Allow"
      Action   = ["logs:DescribeLogGroups"]
      Resource = "*"
    },
    {
      Sid    = "ReadLogs"
      Effect = "Allow"
      Action = [
        "logs:DescribeLogStreams",
        "logs:FilterLogEvents",
        "logs:GetLogEvents",
        "logs:StartQuery",
      ]
      Resource = [local.log_group_arn, "${local.log_group_arn}:*"]
    },
    {
      Sid      = "ReadLogQueries"
      Effect   = "Allow"
      Action   = ["logs:GetQueryResults", "logs:StopQuery"]
      Resource = "*"
    },
    {
      Sid    = "ReadMetrics"
      Effect = "Allow"
      Action = [
        "cloudwatch:DescribeAlarms",
        "cloudwatch:GetMetricData",
        "cloudwatch:GetMetricStatistics",
        "cloudwatch:ListMetrics",
      ]
      Resource = "*"
    },
    {
      Sid      = "ListBucket"
      Effect   = "Allow"
      Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
      Resource = aws_s3_bucket.data.arn
    },
    {
      Sid      = "ReadObjects"
      Effect   = "Allow"
      Action   = ["s3:GetObject"]
      Resource = "${aws_s3_bucket.data.arn}/*"
    },
    {
      Sid    = "ReadContainers"
      Effect = "Allow"
      Action = [
        "ecs:DescribeClusters",
        "ecs:DescribeServices",
        "ecs:DescribeTaskDefinition",
        "ecs:DescribeTasks",
        "ecs:ListClusters",
        "ecs:ListServices",
        "ecs:ListTasks",
      ]
      Resource = "*"
    },
    {
      Sid      = "FindRepositories"
      Effect   = "Allow"
      Action   = ["ecr:DescribeRepositories"]
      Resource = "*"
    },
    {
      Sid      = "ReadImageList"
      Effect   = "Allow"
      Action   = ["ecr:DescribeImages", "ecr:ListImages"]
      Resource = aws_ecr_repository.app.arn
    },
  ]

  # 書き込み。開発環境のロールにだけ足す。
  write = [
    {
      Sid      = "WriteLogs"
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = [local.log_group_arn, "${local.log_group_arn}:*"]
    },
    {
      Sid       = "WriteMetrics"
      Effect    = "Allow"
      Action    = ["cloudwatch:PutMetricData"]
      Resource  = "*"
      Condition = { StringEquals = { "cloudwatch:namespace" = local.namespace } }
    },
    {
      Sid      = "WriteObjects"
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:DeleteObject"]
      Resource = "${aws_s3_bucket.data.arn}/*"
    },
    {
      Sid      = "UseTable"
      Effect   = "Allow"
      Action   = ["dynamodb:DescribeTable", "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem"]
      Resource = local.table_arn
    },
  ]
}

resource "aws_s3_bucket" "data" {
  bucket_prefix = "${local.prefix}-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_object" "hello" {
  bucket  = aws_s3_bucket.data.id
  key     = "hello.txt"
  content = "hello from ${var.environment}\n"
}

resource "aws_cloudwatch_log_group" "app" {
  name              = local.log_group
  retention_in_days = 7
}

resource "aws_ecs_cluster" "app" {
  name = local.prefix
}

resource "aws_ecr_repository" "app" {
  name         = "${local.prefix}/app"
  force_delete = true
}

# はじめから使えるサービスのほかに、足したサービスを使えることの確認用。書き込める環境にだけ置く。
resource "aws_dynamodb_table" "notes" {
  count        = var.writable ? 1 : 0
  name         = local.prefix
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "id"

  attribute {
    name = "id"
    type = "S"
  }
}

module "role" {
  source = "../../../../infra/modules/target-role"

  name            = "${var.name}-${var.environment}"
  proxy_role_arn  = var.proxy_role_arn
  proxy_public_ip = var.proxy_public_ip
  policy_json = jsonencode({
    Version   = "2012-10-17"
    Statement = concat(local.read, [for statement in local.write : statement if var.writable])
  })
}

output "role_arn" {
  value = module.role.arn
}

output "bucket" {
  value = aws_s3_bucket.data.bucket
}

output "resources" {
  value = {
    account    = local.account
    bucket     = aws_s3_bucket.data.bucket
    log_group  = local.log_group
    namespace  = local.namespace
    cluster    = aws_ecs_cluster.app.name
    repository = aws_ecr_repository.app.name
    table      = local.prefix
  }
}
