# 確認用の、ダミーの開発環境と本番環境。
#
# それぞれのアカウントに、小さなリソース (S3 のバケット、ログ、ECS のクラスター、ECR の
# リポジトリ) と、Agent Box から使うロールを置く。動くアプリは置かない。
#
#   開発環境のロール  読み書きできる
#   本番環境のロール  読み取りだけ。必要な操作を並べる
#
# verify/aws/demo.sh から使う。

terraform {
  required_version = ">= 1.8"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

variable "region" { type = string }
variable "name" { type = string }
variable "dev_profile" { type = string }
variable "prod_profile" { type = string }
variable "proxy_role_arn" { type = string }
variable "proxy_public_ip" { type = string }

provider "aws" {
  alias   = "dev"
  region  = var.region
  profile = var.dev_profile
  default_tags {
    tags = { "agentbox:stack" = "${var.name}-demo" }
  }
}

provider "aws" {
  alias   = "prod"
  region  = var.region
  profile = var.prod_profile
  default_tags {
    tags = { "agentbox:stack" = "${var.name}-demo" }
  }
}

module "dev" {
  source    = "./env"
  providers = { aws = aws.dev }

  environment     = "dev"
  name            = var.name
  region          = var.region
  writable        = true
  proxy_role_arn  = var.proxy_role_arn
  proxy_public_ip = var.proxy_public_ip
}

module "prod" {
  source    = "./env"
  providers = { aws = aws.prod }

  environment     = "prod"
  name            = var.name
  region          = var.region
  writable        = false
  proxy_role_arn  = var.proxy_role_arn
  proxy_public_ip = var.proxy_public_ip
}

# infra に渡す変数。verify/aws/demo.sh が、ファイルに書き出す。
output "infra_variables" {
  value = {
    aws_roles = {
      dev = {
        arn        = module.dev.role_arn
        services   = ["logs", "monitoring", "s3", "ecs", "ecr", "dynamodb"]
        s3_buckets = [module.dev.bucket]
      }
      prod = {
        arn        = module.prod.role_arn
        services   = ["logs", "monitoring", "s3", "ecs", "ecr"]
        s3_buckets = [module.prod.bucket]
      }
    }
    presets = {
      default  = ["dev", "prod"]
      readonly = ["prod"]
    }
    default_preset = "default"
    aws_extra_services = {
      dynamodb = ["dynamodb.${var.region}.amazonaws.com"]
    }
  }
}

output "resources" {
  value = {
    dev  = module.dev.resources
    prod = module.prod.resources
  }
}
