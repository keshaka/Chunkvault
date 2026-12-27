resource "aws_vpc" "main" {
  cidr_block = "10.0.0.0/16"
  tags       = { Name = "chunkvault" }
}

resource "aws_subnet" "main" {
  vpc_id                  = aws_vpc.main.id
  cidr_block              = "10.0.1.0/24"
  map_public_ip_on_launch = true
  tags                    = { Name = "chunkvault" }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "chunkvault" }
}

resource "aws_route_table" "main" {
  vpc_id = aws_vpc.main.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }

  tags = { Name = "chunkvault" }
}

resource "aws_route_table_association" "main" {
  subnet_id      = aws_subnet.main.id
  route_table_id = aws_route_table.main.id
}

# Nothing from the internet on purpose: chunkvault has no login.
resource "aws_security_group" "server" {
  name        = "chunkvault-server"
  description = "Outgoing traffic only"
  vpc_id      = aws_vpc.main.id
}

# The servers of the cluster talk to each other.
resource "aws_vpc_security_group_ingress_rule" "cluster" {
  for_each = {
    "Kubernetes API" = { protocol = "tcp", port = 6443 }
    "kubelet"        = { protocol = "tcp", port = 10250 }
    "Pod network"    = { protocol = "udp", port = 8472 }
  }

  security_group_id            = aws_security_group.server.id
  referenced_security_group_id = aws_security_group.server.id
  description                  = each.key
  ip_protocol                  = each.value.protocol
  from_port                    = each.value.port
  to_port                      = each.value.port
}

resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.server.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}
