# Agent Box。セッションごとのEC2は、管理が、この起動テンプレートから作る。

data "aws_iam_policy_document" "box" {
  statement {
    sid       = "ReceiveInstructions"
    actions   = ["sqs:GetQueueUrl", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
    resources = [local.session_queue_arns]
  }

  statement {
    sid       = "PostAnswers"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.outbox.arn]
  }

  statement {
    sid       = "ReadProxyCaCertificate"
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.proxy_ca.arn]
  }

  # 自分のEC2に限って、状態の目印を付け、停止する。
  statement {
    sid       = "ReportAndStopSelf"
    actions   = ["ec2:CreateTags", "ec2:StopInstances"]
    resources = ["arn:aws:ec2:${var.region}:${local.account_id}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ARN"
      values   = ["$${ec2:SourceInstanceARN}"]
    }
  }

  dynamic "statement" {
    for_each = length(var.assumable_role_arns) > 0 ? [1] : []
    content {
      sid       = "SwitchRoles"
      actions   = ["sts:AssumeRole"]
      resources = var.assumable_role_arns
    }
  }
}

resource "aws_iam_role" "box" {
  name               = "${var.name}-box"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

resource "aws_iam_role_policy" "box" {
  name   = "box"
  role   = aws_iam_role.box.id
  policy = data.aws_iam_policy_document.box.json
}

resource "aws_iam_instance_profile" "box" {
  name = "${var.name}-box"
  role = aws_iam_role.box.name
}

resource "aws_launch_template" "box" {
  name          = "${var.name}-box"
  image_id      = var.box_ami_id
  instance_type = var.box_instance_type

  # 管理は、版を指定せずに、この起動テンプレートから作る。その場合に使われるのは既定の版。
  # 設定を変えたら、既定の版も新しい版に進める。進めないと、古いイメージで作り続ける。
  update_default_version = true

  iam_instance_profile {
    arn = aws_iam_instance_profile.box.arn
  }

  network_interfaces {
    subnet_id                   = aws_subnet.box.id
    security_groups             = [aws_security_group.box.id]
    associate_public_ip_address = false
  }

  # 起動時に Agent Box が読む設定。認証情報は含めない。
  user_data = base64encode(jsonencode({
    region       = var.region
    proxy_url    = local.proxy_url
    queue_prefix = local.session_queue_prefix
    outbox_url   = aws_sqs_queue.outbox.url
    ca_parameter = local.ca_parameter_name
  }))

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    # セッションの名前を、EC2 の目印から読めるようにする。
    instance_metadata_tags = "enabled"
  }

  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_type = "gp3"
      volume_size = var.box_volume_gb
      encrypted   = true
    }
  }
}
