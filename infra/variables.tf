variable "region" {
  description = "一式を置くリージョン"
  type        = string
}

variable "name" {
  description = "リソースの名前の先頭に付ける文字列"
  type        = string
  default     = "agentbox"
}

variable "proxy_ami_id" {
  description = "プロキシのマシンイメージ。scripts/upload-image.sh で作る"
  type        = string
}

variable "box_ami_id" {
  description = "Agent Box のマシンイメージ。scripts/upload-image.sh で作る"
  type        = string
}

variable "token_parameter_name" {
  description = "本物のトークンを置く Parameter Store の名前。値は OpenTofu の外で、手動で登録する"
  type        = string
  default     = "/agentbox/anthropic-token"
}

variable "codex_token_parameter_name" {
  description = "Codex のアクセストークンを置く Parameter Store の名前。値は OpenTofu の外で、手動で登録する。Codex を使わないなら、登録しなくてよい"
  type        = string
  default     = "/agentbox/codex-token"
}

variable "box_runner" {
  description = "Agent Box で動かすエージェント。claude か codex"
  type        = string
  default     = "claude"

  validation {
    condition     = contains(["claude", "codex"], var.box_runner)
    error_message = "box_runner は claude か codex。"
  }
}

variable "vpc_cidr" {
  description = "ネットワークのアドレスの範囲"
  type        = string
  default     = "10.90.0.0/16"
}

variable "proxy_instance_type" {
  type    = string
  default = "t3.small"
}

variable "box_instance_type" {
  type    = string
  default = "t3.medium"
}

variable "box_volume_gb" {
  description = "Agent Box のディスクの大きさ"
  type        = number
  default     = 30
}

variable "box_idle_seconds" {
  description = "Agent Box が、指示のないまま自分で停止するまでの秒数"
  type        = number
  default     = 900
}

variable "aws_roles" {
  description = <<-EOT
    Agent Box から使えるロール。別名から、ロールへの対応。ロールは、ほかのアカウントに置ける
    (infra/modules/target-role)。Agent Box の中では、別名が AWS CLI のプロファイルの名前になる。
      arn         プロキシが引き受けるロール
      services    このロールで使えるサービス。logs、monitoring、s3、ecs、ecr と、
                  aws_extra_services に足したものから選ぶ
      s3_buckets  このロールで使える S3 のバケット
  EOT
  type = map(object({
    arn        = string
    services   = list(string)
    s3_buckets = optional(list(string), [])
  }))
  default = {}

  validation {
    condition     = !contains(keys(var.aws_roles), "box")
    error_message = "別名 box は、Agent Box 自身の動作に使うので、指定できません。"
  }
}

variable "aws_extra_services" {
  description = <<-EOT
    ロールで使えるサービスに、足すもの。署名上のサービス名から、API のホスト名の一覧への対応。
    例: { lambda = ["lambda.ap-northeast-1.amazonaws.com"] }
    書けるのは、プロキシと同じリージョンの API だけ。全リージョン共通の API (IAM など) と、
    STS、Agent Box 自身が使う SQS と EC2 は、足せない。
    足したサービスを使えるのは、aws_roles の services に書いたロールだけ。
  EOT
  type        = map(list(string))
  default     = {}

  validation {
    condition = alltrue([
      for service in keys(var.aws_extra_services) :
      !contains(["logs", "monitoring", "s3", "ecs", "ecr", "sqs", "ec2", "sts", "iam", "organizations", "sso"], service)
    ])
    error_message = "はじめから使えるサービス (logs、monitoring、s3、ecs、ecr) と、sqs、ec2、sts、iam、organizations、sso は、足せません。"
  }
}

variable "presets" {
  description = "定型。名前から、そのセッションで使えるロールの別名の一覧への対応"
  type        = map(list(string))
  default     = {}
}

variable "default_preset" {
  description = "定型を指定しないセッションに使う定型。空なら、どのロールも使えない"
  type        = string
  default     = ""
}

variable "proxy_extra_destinations" {
  description = "プロキシの規則に足す宛先。形は proxy/agentbox_proxy.py を参照"
  type        = any
  default     = []
}

variable "patrol_enabled" {
  description = "見回りを定期的に動かすか"
  type        = bool
  default     = true
}
