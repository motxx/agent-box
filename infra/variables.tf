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
