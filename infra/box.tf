# Agent Box。セッションごとのEC2は、管理が、この起動テンプレートから作る。
#
# Agent Box のEC2には、ロールを付けない。持つのは、仮の認証情報だけ。
# AWS への要求は、プロキシが、下のロールを引き受けて署名し直す。

locals {
  # 1台の Agent Box に許す操作。プロキシは、ロールを引き受けるときにこれを重ねる。
  # そのとき、$${session} と $${instance_id} を、要求を出した Agent Box の値に置き換える。
  box_session_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReceiveInstructions"
        Effect   = "Allow"
        Action   = ["sqs:GetQueueUrl", "sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = "arn:aws:sqs:${var.region}:${local.account_id}:${local.session_queue_prefix}-$${session}.fifo"
      },
      {
        Sid      = "PostAnswers"
        Effect   = "Allow"
        Action   = "sqs:SendMessage"
        Resource = aws_sqs_queue.outbox.arn
      },
      {
        Sid      = "StopSelf"
        Effect   = "Allow"
        Action   = "ec2:StopInstances"
        Resource = "arn:aws:ec2:${var.region}:${local.account_id}:instance/$${instance_id}"
      },
      {
        # 付けられる目印は、状態を知らせる2つだけ。セッションの目印は、書き換えられない。
        # プロキシは、セッションの目印で Agent Box を見分ける。
        Sid      = "ReportState"
        Effect   = "Allow"
        Action   = "ec2:CreateTags"
        Resource = "arn:aws:ec2:${var.region}:${local.account_id}:instance/$${instance_id}"
        Condition = {
          "ForAllValues:StringEquals" = {
            "aws:TagKeys" = ["agentbox:recv", "agentbox:busy"]
          }
        }
      },
    ]
  })

  # ロール自体に付ける権限。上と同じ内容で、セッションとEC2を限らないもの。
  # 実際に使える範囲は、プロキシが重ねる権限との共通部分になる。
  box_role_policy = replace(
    replace(local.box_session_policy, "$${session}", "*"),
    "$${instance_id}", "*",
  )
}

# このロールを引き受けられるのは、プロキシだけ。
data "aws_iam_policy_document" "box_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.proxy.arn]
    }
  }
}

resource "aws_iam_role" "box" {
  name               = "${var.name}-box"
  assume_role_policy = data.aws_iam_policy_document.box_assume.json
}

resource "aws_iam_role_policy" "box" {
  name   = "box"
  role   = aws_iam_role.box.id
  policy = local.box_role_policy
}

resource "aws_launch_template" "box" {
  name          = "${var.name}-box"
  image_id      = var.box_ami_id
  instance_type = var.box_instance_type

  # 管理は、版を指定せずに、この起動テンプレートから作る。その場合に使われるのは既定の版。
  # 設定を変えたら、既定の版も新しい版に進める。進めないと、古いイメージで作り続ける。
  update_default_version = true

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
    idle_seconds = var.box_idle_seconds
    runner       = var.box_runner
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
