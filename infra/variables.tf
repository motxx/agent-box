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

variable "vpc_cidr" {
  description = "ネットワークのアドレスの範囲"
  type        = string
  default     = "10.90.0.0/16"
}

variable "proxy_instance_type" {
  type    = string
  default = "t4g.small"
}

variable "box_instance_type" {
  type    = string
  default = "t4g.medium"
}

variable "box_volume_gb" {
  description = "Agent Box のディスクの大きさ"
  type        = number
  default     = 30
}

variable "assumable_role_arns" {
  description = "Agent Box が切り替えて使えるロール。開発環境や本番環境のアカウントに置いたもの"
  type        = list(string)
  default     = []
}

variable "patrol_enabled" {
  description = "見回りを定期的に動かすか"
  type        = bool
  default     = true
}
