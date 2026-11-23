# 管理と見回り。

locals {
  agentbox_sources = fileset("${path.module}/../agentbox", "*.py")
}

data "archive_file" "agentbox" {
  type        = "zip"
  output_path = "${path.module}/.build/agentbox.zip"

  dynamic "source" {
    for_each = local.agentbox_sources
    content {
      filename = "agentbox/${source.value}"
      content  = file("${path.module}/../agentbox/${source.value}")
    }
  }
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# --- 管理 ---

data "aws_iam_policy_document" "control" {
  statement {
    sid       = "ReadInbox"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
    resources = [aws_sqs_queue.inbox.arn]
  }

  statement {
    sid       = "SessionRecords"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem"]
    resources = [aws_dynamodb_table.sessions.arn]
  }

  statement {
    sid       = "SessionQueues"
    actions   = ["sqs:CreateQueue", "sqs:TagQueue", "sqs:GetQueueUrl", "sqs:SendMessage"]
    resources = [local.session_queue_arns]
  }

  statement {
    sid       = "DescribeBoxes"
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }

  # 作成は、この起動テンプレートからだけ。
  statement {
    sid       = "CreateBoxes"
    actions   = ["ec2:RunInstances"]
    resources = ["*"]
    condition {
      test     = "ArnEquals"
      variable = "ec2:LaunchTemplate"
      values   = [aws_launch_template.box.arn]
    }
  }

  statement {
    sid       = "TagBoxesOnCreate"
    actions   = ["ec2:CreateTags"]
    resources = ["arn:aws:ec2:${var.region}:${local.account_id}:*/*"]
    condition {
      test     = "StringEquals"
      variable = "ec2:CreateAction"
      values   = ["RunInstances"]
    }
  }

  # 起動は、セッションの目印が付いたEC2だけ。停止は許可しない。
  statement {
    sid       = "StartBoxes"
    actions   = ["ec2:StartInstances"]
    resources = ["arn:aws:ec2:${var.region}:${local.account_id}:instance/*"]
    condition {
      test     = "StringLike"
      variable = "aws:ResourceTag/agentbox:session"
      values   = ["*"]
    }
  }

  statement {
    sid       = "PassBoxRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.box.arn]
  }
}

resource "aws_iam_role" "control" {
  name               = "${var.name}-control"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy" "control" {
  name   = "control"
  role   = aws_iam_role.control.id
  policy = data.aws_iam_policy_document.control.json
}

resource "aws_iam_role_policy_attachment" "control_logs" {
  role       = aws_iam_role.control.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_lambda_function" "control" {
  function_name    = "${var.name}-control"
  role             = aws_iam_role.control.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "agentbox.lambda_handlers.control_handler"
  filename         = data.archive_file.agentbox.output_path
  source_code_hash = data.archive_file.agentbox.output_base64sha256
  timeout          = 60
  memory_size      = 256

  environment {
    variables = {
      AGENTBOX_SESSIONS_TABLE     = aws_dynamodb_table.sessions.name
      AGENTBOX_QUEUE_PREFIX       = local.session_queue_prefix
      AGENTBOX_LAUNCH_TEMPLATE_ID = aws_launch_template.box.id
    }
  }
}

resource "aws_lambda_event_source_mapping" "control" {
  event_source_arn        = aws_sqs_queue.inbox.arn
  function_name           = aws_lambda_function.control.arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]
}

# --- 見回り ---

data "aws_iam_policy_document" "patrol" {
  statement {
    sid       = "ListSessions"
    actions   = ["dynamodb:Scan"]
    resources = [aws_dynamodb_table.sessions.arn]
  }

  statement {
    sid       = "SendTicks"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.inbox.arn]
  }
}

resource "aws_iam_role" "patrol" {
  name               = "${var.name}-patrol"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy" "patrol" {
  name   = "patrol"
  role   = aws_iam_role.patrol.id
  policy = data.aws_iam_policy_document.patrol.json
}

resource "aws_iam_role_policy_attachment" "patrol_logs" {
  role       = aws_iam_role.patrol.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_lambda_function" "patrol" {
  function_name    = "${var.name}-patrol"
  role             = aws_iam_role.patrol.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "agentbox.lambda_handlers.patrol_handler"
  filename         = data.archive_file.agentbox.output_path
  source_code_hash = data.archive_file.agentbox.output_base64sha256
  timeout          = 60
  memory_size      = 256

  environment {
    variables = {
      AGENTBOX_SESSIONS_TABLE = aws_dynamodb_table.sessions.name
      AGENTBOX_INBOX_URL      = aws_sqs_queue.inbox.url
    }
  }
}

resource "aws_cloudwatch_event_rule" "patrol" {
  name                = "${var.name}-patrol"
  schedule_expression = "rate(1 minute)"
  state               = var.patrol_enabled ? "ENABLED" : "DISABLED"
}

resource "aws_cloudwatch_event_target" "patrol" {
  rule = aws_cloudwatch_event_rule.patrol.name
  arn  = aws_lambda_function.patrol.arn
}

resource "aws_lambda_permission" "patrol" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.patrol.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.patrol.arn
}
