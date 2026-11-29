# プロキシ。常設。
#
# Agent Box の通信は、すべてここを通る。本物の認証情報を持つのは、プロキシだけ。
# - Anthropic と Codex のトークンは、Parameter Store から読む。
# - AWS への要求は、Agent Box のロールを引き受けて、署名し直す。

data "aws_caller_identity" "current" {}

locals {
  account_id         = data.aws_caller_identity.current.account_id
  parameter_arn_base = "arn:aws:ssm:${var.region}:${local.account_id}:parameter"

  # Agent Box の仮の認証情報。プロキシが、本物に差し替える。agentbox/box_setup.py と同じ値。
  placeholder = "agent-box-placeholder"
  # Codex は、"at-" で始まる値だけをアクセストークンとして扱う。
  codex_placeholder = "at-${local.placeholder}"
  codex_paths = {
    "auth.openai.com" = ["/api/accounts/v1/user-auth-credential/whoami"]
    "chatgpt.com"     = ["/backend-api/codex/", "/backend-api/wham/"]
  }

  # サービスごとの、API のホスト名。ここにないホスト名は、プロキシが通さない。
  # ECR は、API だけ。イメージの取得 (docker pull) に使うホスト名は、含めない。
  aws_service_hosts = merge(var.aws_extra_services, {
    logs       = ["logs.${var.region}.amazonaws.com"]
    monitoring = ["monitoring.${var.region}.amazonaws.com"]
    s3         = ["s3.${var.region}.amazonaws.com", "*.s3.${var.region}.amazonaws.com"]
    ecs        = ["ecs.${var.region}.amazonaws.com"]
    ecr        = ["api.ecr.${var.region}.amazonaws.com"]
  })
  box_hosts         = [for service in ["sqs", "ec2"] : "${service}.${var.region}.amazonaws.com"]
  aws_role_services = distinct(flatten([for role in values(var.aws_roles) : role.services]))

  # プロキシの規則。形は proxy/agentbox_proxy.py を参照。
  # 規則は、プロキシの起動時の情報に入る。変えても、イメージは作り直さない。
  proxy_rules = {
    mode = "enforce"
    destinations = concat(
      [
        {
          host             = "api.anthropic.com"
          signer           = "bearer"
          header           = "authorization"
          prefix           = "Bearer "
          placeholder      = local.placeholder
          secret_parameter = var.token_parameter_name
        },
      ],
      # Codex は、開始時に auth.openai.com でトークンの持ち主を確かめ、chatgpt.com で応答を得る。
      # トークンは、Codex が使うパスにだけ付ける。
      [
        for host, paths in local.codex_paths : {
          host             = host
          signer           = "bearer"
          header           = "authorization"
          prefix           = "Bearer "
          placeholder      = local.codex_placeholder
          secret_parameter = var.codex_token_parameter_name
          paths            = paths
        }
      ],
      # Agent Box が指示を受け取り、答えを送り、自分の状態を知らせるための宛先。
      [
        for service in ["sqs", "ec2"] : {
          host    = "${service}.${var.region}.amazonaws.com"
          signer  = "aws"
          service = service
          role    = "box"
        }
      ],
      # ほかのロールで使うサービス。ロールは、Agent Box が、プロファイルで選ぶ。
      flatten([
        for service in local.aws_role_services : [
          for host in lookup(local.aws_service_hosts, service, []) : {
            host    = host
            signer  = "aws"
            service = service
          }
        ]
      ]),
      var.proxy_extra_destinations,
    )
    passthrough = []
    aws = {
      region = var.region
      vpc_id = aws_vpc.this.id
      roles = merge(
        {
          for alias, role in var.aws_roles : alias => {
            arn        = role.arn
            services   = role.services
            s3_buckets = role.s3_buckets
          }
        },
        {
          box = {
            arn            = aws_iam_role.box.arn
            session_policy = jsondecode(local.box_session_policy)
          }
        },
      )
      presets        = var.presets
      default_preset = var.default_preset
    }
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
    sid     = "ReadRealToken"
    actions = ["ssm:GetParameter"]
    resources = [
      "${local.parameter_arn_base}${var.token_parameter_name}",
      "${local.parameter_arn_base}${var.codex_token_parameter_name}",
    ]
  }

  # 要求の送り元のアドレスから、Agent Box のセッションを求める。
  statement {
    sid       = "IdentifySenders"
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }

  statement {
    sid       = "SignForBoxes"
    actions   = ["sts:AssumeRole"]
    resources = concat([aws_iam_role.box.arn], [for role in values(var.aws_roles) : role.arn])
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

  # 変えると、プロキシを止めて起動し直す。EC2 は作り直さないので、プロキシの証明書は変わらない。
  user_data = jsonencode({
    region = var.region
    rules  = local.proxy_rules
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

  lifecycle {
    precondition {
      condition = alltrue(flatten([
        for role in values(var.aws_roles) : [
          for service in role.services : contains(keys(local.aws_service_hosts), service)
        ]
      ]))
      error_message = "aws_roles の services に、使えないサービスがあります。logs、monitoring、s3、ecs、ecr のほかは、aws_extra_services に足してください。"
    }
    precondition {
      condition = alltrue(flatten([
        for hosts in values(var.aws_extra_services) : [
          for host in hosts :
          endswith(lower(host), ".${var.region}.amazonaws.com") && !contains(local.box_hosts, lower(host))
        ]
      ]))
      error_message = "aws_extra_services に書けるのは、プロキシと同じリージョンの API のホスト名だけです。Agent Box 自身が使う SQS と EC2 のホスト名は、書けません。"
    }
  }

  depends_on = [aws_internet_gateway.this]
}

# プロキシが外に出るときのアドレスを、固定する。プロキシを作り直しても変わらない。
# ほかのアカウントに置くロールで、「このアドレスからの要求だけ」という条件を書けるようにするため。
resource "aws_eip" "proxy" {
  domain = "vpc"
  tags   = { Name = "${var.name}-proxy" }

  depends_on = [aws_internet_gateway.this]
}

resource "aws_eip_association" "proxy" {
  allocation_id = aws_eip.proxy.id
  instance_id   = aws_instance.proxy.id
}
