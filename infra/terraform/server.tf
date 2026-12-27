# The newest Ubuntu 24.04 image, published by Canonical.
data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

# Lets the server register with Session Manager, so no port has to be open.
resource "aws_iam_role" "server" {
  name = "chunkvault-server"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.server.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "server" {
  name = "chunkvault-server"
  role = aws_iam_role.server.name
}

# Servers with this token may join the cluster.
resource "random_password" "k3s_token" {
  length  = 48
  special = false
}

locals {
  # Runs once, on the first start of a server.
  install_k3s = <<-SCRIPT
    #!/bin/sh
    set -eu
    curl -sSfL --retry 10 --retry-all-errors -o /tmp/k3s.sh https://get.k3s.io
    export INSTALL_K3S_VERSION='${var.k3s_version}' K3S_TOKEN='${random_password.k3s_token.result}'
  SCRIPT
}

resource "aws_instance" "server" {
  ami                    = data.aws_ssm_parameter.ubuntu.insecure_value
  instance_type          = "t3.small"
  subnet_id              = aws_subnet.main.id
  vpc_security_group_ids = [aws_security_group.server.id]
  iam_instance_profile   = aws_iam_instance_profile.server.name
  user_data              = "${local.install_k3s}sh /tmp/k3s.sh server --disable traefik\n"

  root_block_device {
    volume_type = "gp3"
    volume_size = 20
    encrypted   = true
  }

  # The limit of 1 keeps containers from reading the token above.
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  credit_specification {
    cpu_credits = "standard"
  }

  # A newer Ubuntu image or k3s version must not touch a running server.
  lifecycle {
    ignore_changes = [ami, user_data]
  }

  tags = { Name = "chunkvault" }
}

resource "aws_instance" "worker" {
  count = var.workers

  ami                    = data.aws_ssm_parameter.ubuntu.insecure_value
  instance_type          = "t3.small"
  subnet_id              = aws_subnet.main.id
  vpc_security_group_ids = [aws_security_group.server.id]
  iam_instance_profile   = aws_iam_instance_profile.server.name
  user_data              = "${local.install_k3s}sh /tmp/k3s.sh agent --server https://${aws_instance.server.private_ip}:6443\n"

  root_block_device {
    volume_type = "gp3"
    volume_size = 20
    encrypted   = true
  }

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  credit_specification {
    cpu_credits = "standard"
  }

  lifecycle {
    ignore_changes = [ami, user_data]
  }

  tags = { Name = "chunkvault-worker-${count.index + 1}" }
}

output "instance_id" {
  value = aws_instance.server.id
}

output "worker_ids" {
  value = aws_instance.worker[*].id
}
