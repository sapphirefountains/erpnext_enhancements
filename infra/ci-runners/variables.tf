# ---------------------------------------------------------------------------
# Where the runners live
# ---------------------------------------------------------------------------

variable "project_id" {
  description = "The runners' own Google Cloud project. Never the ERPNext project."
  type        = string
  validation {
    # The ERPNext project holds production. The runners run code from every pull request, so they
    # get a project of their own, with no road into that one. Google accepts a project's number
    # wherever it takes its ID, so both are refused: the ERPNext project's ID, then its number.
    condition     = !contains(["erpnext-465317", "1030786698237"], var.project_id) && length(var.project_id) > 0
    error_message = "project_id must be the runners' own project, not the ERPNext project."
  }
}

variable "region" {
  description = "Region for the subnet, the reconciler, its schedule and its image repository."
  type        = string
  default     = "us-east1"
}

variable "zones" {
  description = "Zones a runner VM may start in. The reconciler picks one at random for each VM, so a zone short of Spot capacity is tried less on the next pass."
  type        = list(string)
  default     = ["us-east1-b", "us-east1-c", "us-east1-d"]
}

variable "subnet_cidr" {
  description = "The runners' subnet. It is private to their own network, so it may overlap any other network's."
  type        = string
  default     = "10.80.0.0/24"
}

variable "use_cloud_nat" {
  description = "false: each VM gets an ephemeral external IP to reach GitHub and Ubuntu's mirrors (cheaper). true: no external IPs, and Cloud NAT instead, for an organization policy that forbids them."
  type        = bool
  default     = false
}

# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------

variable "github_org" {
  description = "The GitHub organization the runners register in."
  type        = string
}

variable "github_repos" {
  description = "Repositories whose queued jobs start runners. Before the flip: only the scratch private repository the runners are proven on. This repository goes in only after it is private (README.md, owner step 12). The reconciler skips any that is not private, and logs it as an ERROR."
  type        = list(string)
}

variable "github_app_id" {
  description = "The GitHub App's client ID (or app ID). Not a secret; its private key is, and lives only in Secret Manager."
  type        = string
}

variable "runner_label" {
  description = "The label the runners carry and the CI_RUNNER_LABEL repository variable names. Never a GitHub-hosted label."
  type        = string
  default     = "gcp-ci"
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]*$", var.runner_label)) && var.runner_label != "self-hosted" && !can(regex("^(ubuntu|windows|macos)-", var.runner_label))
    error_message = "runner_label must be a label of these runners alone: lowercase, not self-hosted, not a GitHub-hosted label."
  }
}

variable "runner_group_id" {
  description = "The organization runner group. 1 is the Default group, the only one GitHub Free has; by default it serves private repositories only."
  type        = number
  default     = 1
}

# The runner release, pinned. Bump both together from https://github.com/actions/runner/releases
# (the release notes list each file's SHA-256). README.md, "Runner versions".
variable "runner_version" {
  description = "actions/runner release each VM downloads."
  type        = string
  default     = "2.339.0"
  validation {
    condition     = can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+$", var.runner_version))
    error_message = "runner_version must look like 2.339.0."
  }
}

variable "runner_sha256" {
  description = "SHA-256 of actions-runner-linux-x64-<runner_version>.tar.gz. The VM refuses a download that does not match."
  type        = string
  default     = "f0838d46be1acab720e7d01fdb60ff7b3b5b6c763c3de9d045aadfcbbb4a1599"
  validation {
    condition     = can(regex("^[0-9a-f]{64}$", var.runner_sha256))
    error_message = "runner_sha256 must be 64 lowercase hex digits."
  }
}

# ---------------------------------------------------------------------------
# The VMs
# ---------------------------------------------------------------------------

variable "machine_type" {
  description = "2 vCPUs and 8 GB, as GitHub's ubuntu-latest on a private repository."
  type        = string
  default     = "e2-standard-2"
}

variable "image" {
  description = "Boot image. A family, so each VM boots the newest patched image Canonical has published. 26.04 matches GitHub's ubuntu-latest."
  type        = string
  default     = "projects/ubuntu-os-cloud/global/images/family/ubuntu-2604-lts-amd64"
}

variable "boot_disk_gb" {
  type    = number
  default = 30
}

variable "provisioning_model" {
  description = "SPOT costs about 40% of STANDARD, and Google may take a Spot VM back mid-job (the job then fails and is re-run). Set STANDARD if that happens often."
  type        = string
  default     = "SPOT"
  validation {
    condition     = contains(["SPOT", "STANDARD"], var.provisioning_model)
    error_message = "provisioning_model must be SPOT or STANDARD."
  }
}

variable "max_runners" {
  description = "Most runner VMs at once. Each PR push queues three jobs."
  type        = number
  default     = 6
}

variable "min_idle_runners" {
  description = "Runners kept online and idle to skip the boot wait. 0 scales to zero."
  type        = number
  default     = 0
}

variable "max_run_minutes" {
  description = "Compute deletes a runner VM after this long, whatever it is doing. Above the longest job's timeout (the secret scan's 60) plus boot."
  type        = number
  default     = 75
}

variable "boot_timeout_seconds" {
  description = "A VM whose runner is not online by then is deleted."
  type        = number
  default     = 600
}

variable "idle_reap_after_seconds" {
  description = "An idle runner this old, with nothing queued, is deleted (beyond min_idle_runners)."
  type        = number
  default     = 900
}

variable "breaker_failures" {
  description = "The circuit breaker opens after this many VMs in a row whose runner never took a job, and makes no VM for breaker_cooloff_minutes."
  type        = number
  default     = 3
  validation {
    condition     = var.breaker_failures >= 1
    error_message = "breaker_failures must be at least 1."
  }
}

variable "breaker_cooloff_minutes" {
  description = "How long the open breaker makes no VM. After it, one VM at a time until a runner comes online."
  type        = number
  default     = 60
  validation {
    condition     = var.breaker_cooloff_minutes >= 1
    error_message = "breaker_cooloff_minutes must be at least 1."
  }
}

# ---------------------------------------------------------------------------
# The alert
# ---------------------------------------------------------------------------

variable "alert_email" {
  description = "Where the alert goes when the breaker opens or a watched repository is not private. Set it in ci-runners.tfvars, which is git-ignored; never in a committed file. Empty: the alert shows in the console only."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------------------
# The reconciler
# ---------------------------------------------------------------------------

variable "reconciler_image" {
  description = "The reconciler image, by digest. Empty on the first apply (the image repository must exist before the image can be pushed); empty again to stop making runners."
  type        = string
  default     = ""
}

variable "reconcile_schedule" {
  description = "Cron, UTC. Every minute: a queued job waits up to a minute before its VM starts."
  type        = string
  default     = "* * * * *"
}
