variable "workers" {
  description = "Servers added to the first one. 2 gives a cluster of three."
  type        = number
  default     = 0

  validation {
    condition     = contains([0, 1, 2], var.workers)
    error_message = "Choose 0, 1 or 2."
  }
}

variable "k3s_version" {
  description = "Kubernetes version installed on new servers."
  type        = string
  default     = "v1.37.4+k3s1"
}
