output "inbox_url" {
  description = "手元のコマンドに渡す、管理の受信箱"
  value       = aws_sqs_queue.inbox.url
}

output "outbox_url" {
  description = "手元のコマンドに渡す、答えの待ち行列"
  value       = aws_sqs_queue.outbox.url
}

output "cli_env" {
  description = "手元のコマンドを使う前に設定する環境変数"
  value       = <<-EOT
    export AWS_REGION=${var.region}
    export AGENTBOX_INBOX_URL=${aws_sqs_queue.inbox.url}
    export AGENTBOX_OUTBOX_URL=${aws_sqs_queue.outbox.url}
  EOT
}

output "token_parameter_name" {
  description = "本物のトークンを登録する Parameter Store の名前"
  value       = var.token_parameter_name
}

output "codex_token_parameter_name" {
  description = "Codex のアクセストークンを登録する Parameter Store の名前"
  value       = var.codex_token_parameter_name
}

output "proxy_role_arn" {
  description = "プロキシのロール。ほかのアカウントに置くロールが、切り替え元として信頼する"
  value       = aws_iam_role.proxy.arn
}

output "proxy_public_ip" {
  description = "プロキシが外に出るときのアドレス。プロキシを作り直しても変わらない"
  value       = aws_eip.proxy.public_ip
}
