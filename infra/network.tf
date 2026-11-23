# ネットワーク。
#
# - プロキシの区画だけが、外に出られる。
# - Agent Box の区画には、外への経路がない。届くのは、プロキシだけ。

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  az               = data.aws_availability_zones.available.names[0]
  proxy_cidr       = cidrsubnet(var.vpc_cidr, 8, 0)
  box_cidr         = cidrsubnet(var.vpc_cidr, 8, 1)
  proxy_private_ip = cidrhost(local.proxy_cidr, 10)
  proxy_port       = 8080
  proxy_url        = "http://${local.proxy_private_ip}:${local.proxy_port}"
}

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = var.name }
}

resource "aws_subnet" "proxy" {
  vpc_id            = aws_vpc.this.id
  cidr_block        = local.proxy_cidr
  availability_zone = local.az
  tags              = { Name = "${var.name}-proxy" }
}

resource "aws_subnet" "box" {
  vpc_id            = aws_vpc.this.id
  cidr_block        = local.box_cidr
  availability_zone = local.az
  tags              = { Name = "${var.name}-box" }
}

resource "aws_route_table" "proxy" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name}-proxy" }

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
}

resource "aws_route_table_association" "proxy" {
  subnet_id      = aws_subnet.proxy.id
  route_table_id = aws_route_table.proxy.id
}

# 外への経路を持たない。
resource "aws_route_table" "box" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name}-box" }
}

resource "aws_route_table_association" "box" {
  subnet_id      = aws_subnet.box.id
  route_table_id = aws_route_table.box.id
}

resource "aws_security_group" "proxy" {
  name        = "${var.name}-proxy"
  description = "Agent Box proxy"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${var.name}-proxy" }
}

resource "aws_security_group" "box" {
  name        = "${var.name}-box"
  description = "Agent Box"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${var.name}-box" }
}

resource "aws_vpc_security_group_ingress_rule" "proxy_from_box" {
  security_group_id            = aws_security_group.proxy.id
  description                  = "from Agent Box"
  referenced_security_group_id = aws_security_group.box.id
  ip_protocol                  = "tcp"
  from_port                    = local.proxy_port
  to_port                      = local.proxy_port
}

resource "aws_vpc_security_group_egress_rule" "proxy_https" {
  security_group_id = aws_security_group.proxy.id
  description       = "HTTPS to the internet"
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# Agent Box から出られる先は、プロキシだけ。
resource "aws_vpc_security_group_egress_rule" "box_to_proxy" {
  security_group_id            = aws_security_group.box.id
  description                  = "to the proxy only"
  referenced_security_group_id = aws_security_group.proxy.id
  ip_protocol                  = "tcp"
  from_port                    = local.proxy_port
  to_port                      = local.proxy_port
}
