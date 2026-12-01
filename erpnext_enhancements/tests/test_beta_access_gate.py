"""Bench-free tests for the access gate on TEST's load balancer (v1.861.0).

TEST is a copy of production's disks, personal data included, behind the shared state's
`spot-glb` load balancer. `spot_lb_iap_enabled` puts Identity-Aware Proxy (Google sign-in) on
that load balancer's backend service so the sign-in page is not public. Nothing runs this
Terraform before Nik applies it from his PC, and the same module call builds production's load
balancer, so these hold the shape of the change in place:

* IAP is attached by load balancer name AND backend key, never to production-glb's backend;
* the backend key in load_balancer.tf matches the one configs/load_balancer.yaml declares;
* access is granted on that backend service, not project-wide;
* the gate is off by default and lives in the shared state only;
* no member, client id or secret is committed (the repository is public);
* the client secret stays un-`sensitive`, because it flows into a for_each map.

Run: python -m unittest erpnext_enhancements.tests.test_beta_access_gate -v
"""

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA = REPO_ROOT / "infra"


def _block(text, header):
	"""The block that starts at `header` and ends at the next line that is just a closing brace."""
	start = text.index(header)
	return text[start : text.index("\n}\n", start)]


class BetaAccessGateTests(unittest.TestCase):
	def setUp(self):
		self.lb = (INFRA / "load_balancer.tf").read_text(encoding="utf-8")
		self.lb_yaml = (INFRA / "configs" / "load_balancer.yaml").read_text(encoding="utf-8")
		self.variables = (INFRA / "variables.tf").read_text(encoding="utf-8")

	def test_iap_goes_on_the_spot_backend_only(self):
		self.assertIn(
			"each.key == var.spot_lb_name && bs_k == local.spot_lb_backend_key\n"
			"        ? local.spot_lb_iap_config\n"
			"        : try(bs_v.iap_config, null)",
			self.lb,
		)
		# The config is read in exactly one place, the guarded expression above.
		self.assertEqual(self.lb.count("local.spot_lb_iap_config"), 1)
		self.assertNotRegex(self.lb, r"production_lb_name[^\n]*iap|iap[^\n]*production_lb_name")

	def test_the_backend_key_is_the_one_the_yaml_declares(self):
		key = re.search(r'(?m)^\s+spot_lb_backend_key = "([^"]+)"', self.lb).group(1)
		spot = self.lb_yaml[self.lb_yaml.index("${spot_lb_name}:") :]
		spot = spot[: spot.index("#%{ endif }")]
		self.assertIn(f'default_service: "{key}"', spot)
		self.assertRegex(spot, rf"(?m)^  backend_service_configs:\n    {re.escape(key)}:\n")

	def test_the_gate_is_shared_state_only_and_off_by_default(self):
		self.assertRegex(
			self.lb,
			r'spot_lb_iap_on = var\.deployment_mode == "shared" && local\.has_spot_vm_backend'
			r" && var\.spot_lb_iap_enabled",
		)
		for name, default in (
			("spot_lb_iap_enabled", "false"),
			("spot_lb_iap_members", "[]"),
			("spot_lb_iap_oauth2_client_id", "null"),
			("spot_lb_iap_oauth2_client_secret", "null"),
		):
			with self.subTest(variable=name):
				block = _block(self.variables, f'variable "{name}" {{')
				self.assertRegex(block, rf"(?m)^  default\s+= {re.escape(default)}$")

	def test_the_variable_checks_refuse_the_dangerous_configurations(self):
		enabled = _block(self.variables, 'variable "spot_lb_iap_enabled" {')
		self.assertIn("var.spot_lb_name != var.production_lb_name", enabled)
		members = _block(self.variables, 'variable "spot_lb_iap_members" {')
		self.assertIn("!var.spot_lb_iap_enabled || length(var.spot_lb_iap_members) > 0", members)
		client = _block(self.variables, 'variable "spot_lb_iap_oauth2_client_id" {')
		self.assertIn(
			"(var.spot_lb_iap_oauth2_client_id == null) == (var.spot_lb_iap_oauth2_client_secret == null)",
			client,
		)

	def test_access_is_granted_on_the_backend_service_not_the_project(self):
		grant = _block(self.lb, 'resource "google_iap_web_backend_service_iam_member" "spot_lb_iap_accessor" {')
		self.assertIn('role                = "roles/iap.httpsResourceAccessor"', grant)
		self.assertIn("local.spot_lb_iap_on ? toset(var.spot_lb_iap_members) : toset([])", grant)
		self.assertIn(
			"module.load_balancer[var.spot_lb_name].backend_service_names[local.spot_lb_backend_key]", grant
		)
		for tf in INFRA.glob("*.tf"):
			with self.subTest(file=tf.name):
				for match in re.finditer(r'resource "google_project_iam_\w+"', tf.read_text(encoding="utf-8")):
					body = _block(tf.read_text(encoding="utf-8")[match.start() :], match.group(0))
					self.assertNotIn("iap.httpsResourceAccessor", body)

	def test_nothing_personal_is_committed(self):
		for name in ("test.tfvars", "prod.tfvars"):
			with self.subTest(file=name):
				self.assertNotIn("spot_lb_iap_", (INFRA / name).read_text(encoding="utf-8"))
		template = (INFRA / "shared.tfvars.template").read_text(encoding="utf-8")
		for line in template.splitlines():
			if "spot_lb_iap_" in line:
				with self.subTest(line=line):
					self.assertTrue(line.startswith("# "), "template lines stay commented out")
					for address in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", line):
						self.assertTrue(address.endswith("@example.com"), address)
		ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8") + (
			(INFRA / ".gitignore").read_text(encoding="utf-8") if (INFRA / ".gitignore").exists() else ""
		)
		self.assertRegex(ignored, r"(?m)^(\S*/)?shared\.tfvars$|^\*\.tfvars$")

	def test_the_client_secret_is_not_marked_sensitive(self):
		# It flows through merge() into the map the load balancer module runs for_each over, and
		# Terraform refuses a for_each over a value derived from a sensitive one. The provider
		# marks iap.oauth2_client_secret sensitive itself, so plans still hide it.
		block = _block(self.variables, 'variable "spot_lb_iap_oauth2_client_secret" {')
		self.assertNotIn("sensitive", block)


if __name__ == "__main__":
	unittest.main()
