# Run with: terraform test
# AWS is simulated, so this needs no account and creates nothing.

mock_provider "aws" {}

run "one_server" {
  assert {
    condition     = length(aws_instance.worker) == 0
    error_message = "Without a choice, there must be only one server."
  }

  assert {
    condition = alltrue([
      for rule in aws_vpc_security_group_ingress_rule.cluster :
      rule.cidr_ipv4 == null && rule.cidr_ipv6 == null && rule.referenced_security_group_id != null
    ])
    error_message = "chunkvault has no login, so nothing may be reachable from the internet."
  }
}

run "three_servers" {
  variables {
    workers = 2
  }

  assert {
    condition     = length(aws_instance.worker) == 2
    error_message = "Two workers were asked for."
  }

  assert {
    condition = alltrue([
      for worker in aws_instance.worker :
      strcontains(worker.user_data, "agent --server https://${aws_instance.server.private_ip}:6443")
    ])
    error_message = "The workers must join the first server."
  }
}
