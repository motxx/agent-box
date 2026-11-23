# プロキシ。常設。

data "aws_caller_identity" "current" {}

locals {
  account_id         = data.aws_caller_identity.current.account_id
  parameter_arn_base = "arn:aws:ssm:${var.region}:${local.account_id}:parameter"
  ca_parameter_name  = "/${var.name}/proxy-ca"
}

# プロキシの証明書の公開部分。値は、プロキシが起動時に書き込む。
resource "aws_ssm_parameter" "proxy_ca" {
  name  = local.ca_parameter_name
  type  = "String"
  value = "pending"

  lifecycle {
    ignore_changes = [value]
  }
}

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "proxy" {
  statement {
    sid       = "ReadRealToken"
    actions   = ["ssm:GetParameter"]
    resources = ["${local.parameter_arn_base}${var.token_parameter_name}"]
  }

  statement {
    sid       = "PublishCaCertificate"
    actions   = ["ssm:PutParameter"]
    resources = [aws_ssm_parameter.proxy_ca.arn]
  }
}

resource "aws_iam_role" "proxy" {
  name               = "${var.name}-proxy"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json
}

resource "aws_iam_role_policy" "proxy" {
  name   = "proxy"
  role   = aws_iam_role.proxy.id
  policy = data.aws_iam_policy_document.proxy.json
}

resource "aws_iam_instance_profile" "proxy" {
  name = "${var.name}-proxy"
  role = aws_iam_role.proxy.name
}

resource "aws_instance" "proxy" {
  ami                         = var.proxy_ami_id
  instance_type               = var.proxy_instance_type
  subnet_id                   = aws_subnet.proxy.id
  private_ip                  = local.proxy_private_ip
  associate_public_ip_address = true
  vpc_security_group_ids      = [aws_security_group.proxy.id]
  iam_instance_profile        = aws_iam_instance_profile.proxy.name

  user_data = jsonencode({
    region          = var.region
    token_parameter = var.token_parameter_name
    ca_parameter    = local.ca_parameter_name
  })

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 20
    encrypted   = true
  }

  tags = { Name = "${var.name}-proxy" }

  depends_on = [aws_internet_gateway.this]
}
