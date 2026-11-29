# 待ち行列と、管理の記録。

# 5回失敗した件の移し先。
resource "aws_sqs_queue" "inbox_dead" {
  name                      = "${var.name}-inbox-dead.fifo"
  fifo_queue                = true
  message_retention_seconds = 1209600
}

# 管理の受信箱。セッションごとに順番を保つ。
resource "aws_sqs_queue" "inbox" {
  name                       = "${var.name}-inbox.fifo"
  fifo_queue                 = true
  visibility_timeout_seconds = 360

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.inbox_dead.arn
    # セッションの削除の途中に届いた指示は、削除が終わるまでに、2回は配送をやり直す。
    maxReceiveCount = 5
  })
}

# 答えの待ち行列。
resource "aws_sqs_queue" "outbox" {
  name       = "${var.name}-outbox.fifo"
  fifo_queue = true
}

resource "aws_dynamodb_table" "sessions" {
  name         = "${var.name}-sessions"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "session"

  attribute {
    name = "session"
    type = "S"
  }
}

locals {
  # セッションごとの待ち行列の名前の先頭。待ち行列は、管理が作る。
  session_queue_prefix = "${var.name}-s"
  session_queue_arns   = "arn:aws:sqs:${var.region}:${local.account_id}:${local.session_queue_prefix}-*"
}
