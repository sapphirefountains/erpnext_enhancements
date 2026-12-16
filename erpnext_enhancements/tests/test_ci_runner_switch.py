"""Bench-free checks that CI moves to the organization's own runners only when that is safe.

The heaviest CI jobs can run on ephemeral runners in a Google Cloud project of the organization's
own, instead of on GitHub's metered ones. A repository variable, ``CI_RUNNER_LABEL``, names the
runners' label, and three jobs read it:
- ci.yml's ``unit-tests``;
- ci-suites.yml's ``unit-tests-2``;
- ci.yml's ``secret-scan``.

The variable alone must never be enough. GitHub's hardening guide says self-hosted runners "should
almost never be used for public repositories", because anyone can open a pull request there and run
code on the machine. So each job reads the variable only behind ``github.event.repository.private``:
while the repository is public, a variable set too early still changes nothing. The owner sets it
after the flip, once the runners are proven (infra/docs/private-repo.md, "Our own runners").

This holds the workflows on ``main``, against an accident there. It is not a control against a pull
request: a ``pull_request`` run uses the pull request's own copy of the workflow and of this test, so
a pull request can name the runners' label outright. GitHub's settings are the control for that (the
runner group serves no public repository; fork pull requests run nothing), with the runners' own
reconciler, which makes VMs only for private repositories it watches. The runbook says so, and the
last class below checks that it does.

What this holds:
- the three jobs carry exactly the guarded expression;
- the expression, **evaluated** with GitHub's ``&&``/``||`` rules, gives a GitHub-hosted runner
  for a public repository, an unset variable, or an event with no repository in its payload, and
  the label only for a private repository with the variable set;
- no other job in any workflow can reach a self-hosted runner;
- no workflow that reads the variable can write to the repository, or runs on
  ``pull_request_target`` or ``workflow_run``, which hand a fork's code a privileged token;
- the runbook names the same variable and has the section the workflow comment points to.

The failure direction, if GitHub ever dropped ``private`` from a payload: the guard reads null and
the job falls back to ubuntu-latest. CI keeps running and the bill shows it, rather than the variable
alone sending a public repository's jobs to our runners.

Run: python -m unittest erpnext_enhancements.tests.test_ci_runner_switch -v
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RUNBOOK = ROOT / "infra" / "docs" / "private-repo.md"
VARIABLE = "CI_RUNNER_LABEL"
LABEL = "sapphire-ci"

UNIT = "${{ (github.event.repository.private && vars.CI_RUNNER_LABEL) || 'ubuntu-latest' }}"
SCAN = (
	"${{ (github.event.repository.private && vars.CI_RUNNER_LABEL)"
	" || (github.event_name == 'pull_request' && 'ubuntu-slim') || 'ubuntu-latest' }}"
)
SWITCHED = {
	("ci.yml", "unit-tests"): UNIT,
	("ci-suites.yml", "unit-tests-2"): UNIT,
	("ci.yml", "secret-scan"): SCAN,
}
GITHUB_HOSTED = re.compile(r"^(ubuntu|windows|macos)-[a-z0-9.-]+$")


# --- A small evaluator for the subset of GitHub's expression language these lines use -------------
#
# GitHub's `&&` and `||` return an operand, not a boolean: `a && b` is a when a is falsy, else b;
# `a || b` is a when a is truthy, else b. Falsy is false, 0, '', and null. A missing property is
# null, an unset `vars.X` is '', and `==` compares strings without regard to case. Anything outside
# the subset (a function call, an index) raises, so a later change to these lines fails here loudly
# rather than being evaluated wrongly.

TOKEN = re.compile(
	r"\s*(?:(?P<op>&&|\|\||==|!=|!|\(|\))|'(?P<str>(?:[^']|'')*)'|(?P<name>[A-Za-z_][A-Za-z0-9_.-]*))"
)


def tokenize(text):
	tokens, pos = [], 0
	text = text.strip()
	while pos < len(text):
		match = TOKEN.match(text, pos)
		if not match or match.end() == pos:
			raise ValueError(f"unsupported expression at {text[pos:]!r}")
		pos = match.end()
		if match.group("op"):
			tokens.append(("op", match.group("op")))
		elif match.group("str") is not None:
			tokens.append(("str", match.group("str").replace("''", "'")))
		else:
			tokens.append(("name", match.group("name")))
	return tokens


def truthy(value):
	return not (value is None or value is False or value == 0 or value == "")


def evaluate(expression, context):
	"""Evaluate ``${{ ... }}`` against ``context`` with GitHub's rules for this subset."""
	body = expression.strip()
	if not (body.startswith("${{") and body.endswith("}}")):
		raise ValueError(f"not an expression: {expression!r}")
	tokens = tokenize(body[3:-2])
	pos = 0

	def peek():
		return tokens[pos] if pos < len(tokens) else (None, None)

	def take(expected=None):
		nonlocal pos
		token = peek()
		if token == (None, None) or (expected and token != ("op", expected)):
			raise ValueError(f"expected {expected!r}, got {token!r}")
		pos += 1
		return token

	def resolve(path):
		if path in ("true", "false"):
			return path == "true"
		if path == "null":
			return None
		parts = path.split(".")
		if parts[0] == "vars":
			return context.get("vars", {}).get(".".join(parts[1:]), "")
		value = context
		for part in parts:
			value = value.get(part) if isinstance(value, dict) else None
		return value

	def primary():
		kind, value = take()
		if (kind, value) == ("op", "("):
			result = either()
			take(")")
			return result
		if (kind, value) == ("op", "!"):
			return not truthy(primary())
		if kind == "str":
			return value
		if kind == "name":
			if peek() == ("op", "("):
				raise ValueError(f"function calls are outside the subset: {value}(...)")
			return resolve(value)
		raise ValueError(f"unexpected {value!r}")

	def comparison():
		left = primary()
		if peek() in (("op", "=="), ("op", "!=")):
			_, op = take()
			right = primary()
			if isinstance(left, str) and isinstance(right, str):
				equal = left.lower() == right.lower()
			else:
				equal = left == right
			return equal if op == "==" else not equal
		return left

	def both():
		left = comparison()
		while peek() == ("op", "&&"):
			take("&&")
			right = comparison()
			left = right if truthy(left) else left
		return left

	def either():
		left = both()
		while peek() == ("op", "||"):
			take("||")
			right = both()
			left = left if truthy(left) else right
		return left

	result = either()
	if pos != len(tokens):
		raise ValueError(f"trailing tokens: {tokens[pos:]!r}")
	return result


def context(event_name="pull_request", private=None, label=None, repository=True):
	event = {}
	if repository:
		event["repository"] = {"private": private}
	return {
		"github": {"event_name": event_name, "event": event},
		"vars": {VARIABLE: label} if label is not None else {},
	}


# --- Reading the workflow files ---------------------------------------------------------------------


def workflow_files():
	return sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))


def jobs_and_runners(path):
	"""``{job_id: runs-on value or None}`` for one workflow file, read as text.

	CI installs no YAML library, and these files keep to one shape: ``jobs:`` at column 0, each job
	id at two spaces, its keys at four. A job with no ``runs-on`` maps to None, so a change of shape
	shows up as a failure below instead of a job silently left out.
	"""
	jobs, current, in_jobs = {}, None, False
	for line in path.read_text(encoding="utf-8").splitlines():
		if re.match(r"^\S", line):
			in_jobs = line.rstrip() == "jobs:"
			current = None
			continue
		if not in_jobs:
			continue
		job = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
		if job:
			current = job.group(1)
			jobs[current] = None
			continue
		runs_on = re.match(r"^    runs-on:\s*(.+?)\s*$", line)
		if runs_on and current:
			jobs[current] = runs_on.group(1)
	return jobs


def switched_runners():
	"""``((file, job), runs-on as the file has it)`` for each switched job: the tests below evaluate
	what the workflow says, not what this module expects it to say."""
	return [(key, jobs_and_runners(WORKFLOWS / key[0]).get(key[1]) or "") for key in SWITCHED]


def uses_variable(path):
	return VARIABLE in path.read_text(encoding="utf-8")


class TheEvaluatorFollowsGitHubsRules(unittest.TestCase):
	"""A wrong evaluator would make every test below pass for the wrong reason."""

	def test_and_or_return_operands(self):
		ctx = context(private=True, label=LABEL)
		self.assertEqual(evaluate("${{ '' || 'x' }}", ctx), "x")
		self.assertEqual(evaluate("${{ 'a' || 'x' }}", ctx), "a")
		self.assertIsNone(evaluate("${{ null && 'x' }}", ctx))
		self.assertEqual(evaluate("${{ false || 'a' }}", ctx), "a")
		self.assertEqual(evaluate("${{ true && 'b' }}", ctx), "b")

	def test_missing_properties_are_null_and_unset_variables_empty(self):
		ctx = context(repository=False)
		self.assertIsNone(evaluate("${{ github.event.repository.private }}", ctx))
		self.assertEqual(evaluate("${{ vars.CI_RUNNER_LABEL }}", ctx), "")

	def test_string_equality_ignores_case(self):
		self.assertTrue(evaluate("${{ github.event_name == 'PULL_REQUEST' }}", context()))

	def test_anything_outside_the_subset_raises(self):
		with self.assertRaises(ValueError):
			evaluate("${{ fromJSON(vars.CI_RUNNER_LABEL) }}", context())
		with self.assertRaises(ValueError):
			evaluate("${{ github.event['repository'] }}", context())


class TheSwitchedJobs(unittest.TestCase):
	def test_each_carries_exactly_the_guarded_expression(self):
		for (name, job), expected in SWITCHED.items():
			with self.subTest(file=name, job=job):
				self.assertEqual(jobs_and_runners(WORKFLOWS / name).get(job), expected)

	def test_a_public_repository_never_reaches_the_label(self):
		for (name, job), expression in switched_runners():
			for event in ("pull_request", "push", "schedule", "workflow_dispatch"):
				with self.subTest(file=name, job=job, event=event):
					runner = evaluate(expression, context(event, private=False, label=LABEL))
					self.assertNotEqual(runner, LABEL)
					self.assertRegex(runner, GITHUB_HOSTED)

	def test_an_unset_or_empty_variable_falls_back(self):
		for (name, job), expression in switched_runners():
			for label in (None, ""):
				with self.subTest(file=name, job=job, label=label):
					runner = evaluate(expression, context(private=True, label=label))
					self.assertRegex(runner, GITHUB_HOSTED)

	def test_an_event_with_no_repository_falls_back(self):
		# The nightly schedule may carry no repository object. Its secret walk then stays on
		# GitHub's runner, as before: the safe direction.
		for (name, job), expression in switched_runners():
			with self.subTest(file=name, job=job):
				runner = evaluate(expression, context("schedule", label=LABEL, repository=False))
				self.assertEqual(runner, "ubuntu-latest")

	def test_a_private_repository_with_the_variable_set_runs_on_the_label(self):
		for (name, job), expression in switched_runners():
			for event in ("pull_request", "push"):
				with self.subTest(file=name, job=job, event=event):
					self.assertEqual(evaluate(expression, context(event, private=True, label=LABEL)), LABEL)

	def test_the_fallbacks_are_the_runners_these_jobs_used_before(self):
		public = {"private": False, "label": LABEL}
		runners = dict(switched_runners())
		unit, scan = runners[("ci.yml", "unit-tests")], runners[("ci.yml", "secret-scan")]
		self.assertEqual(runners[("ci-suites.yml", "unit-tests-2")], unit)
		self.assertEqual(evaluate(unit, context("pull_request", **public)), "ubuntu-latest")
		self.assertEqual(evaluate(unit, context("push", **public)), "ubuntu-latest")
		self.assertEqual(evaluate(scan, context("pull_request", **public)), "ubuntu-slim")
		self.assertEqual(evaluate(scan, context("push", **public)), "ubuntu-latest")
		self.assertEqual(evaluate(scan, context("schedule", **public)), "ubuntu-latest")


class NoOtherWayToASelfHostedRunner(unittest.TestCase):
	def test_every_job_names_its_runner(self):
		for path in workflow_files():
			for job, runner in jobs_and_runners(path).items():
				with self.subTest(file=path.name, job=job):
					self.assertIsNotNone(runner, "no runs-on found: did the file's shape change?")

	def test_every_other_job_runs_on_a_github_hosted_label(self):
		for path in workflow_files():
			for job, runner in jobs_and_runners(path).items():
				if (path.name, job) in SWITCHED:
					continue
				with self.subTest(file=path.name, job=job):
					self.assertRegex(runner or "", GITHUB_HOSTED)

	def test_only_the_switched_jobs_mention_the_variable(self):
		allowed = {name for name, _ in SWITCHED}
		for path in workflow_files():
			text = path.read_text(encoding="utf-8")
			with self.subTest(file=path.name):
				self.assertNotIn("self-hosted", "\n".join(r or "" for r in jobs_and_runners(path).values()))
				if path.name not in allowed:
					self.assertNotIn(VARIABLE, text)

	def test_a_workflow_that_reads_the_variable_cannot_write(self):
		write = re.compile(r"^\s+[a-z-]+:\s*write\s*$", re.M)
		for path in workflow_files():
			if not uses_variable(path):
				continue
			text = path.read_text(encoding="utf-8")
			with self.subTest(file=path.name):
				self.assertRegex(text, re.compile(r"^permissions:\n  contents: read$", re.M))
				self.assertIsNone(write.search(text))

	def test_a_workflow_that_reads_the_variable_never_runs_a_forks_code_with_privilege(self):
		for path in workflow_files():
			if not uses_variable(path):
				continue
			text = path.read_text(encoding="utf-8")
			with self.subTest(file=path.name):
				self.assertNotRegex(text, re.compile(r"^  (pull_request_target|workflow_run):", re.M))

	def test_release_never_reads_it(self):
		# Release holds `contents: write` and is triggered by hand as well as by a push.
		self.assertFalse(uses_variable(WORKFLOWS / "release.yml"))


class TheRunbookAgrees(unittest.TestCase):
	def test_it_names_the_variable_and_has_the_section_the_workflow_points_to(self):
		text = RUNBOOK.read_text(encoding="utf-8")
		self.assertIn(VARIABLE, text)
		self.assertRegex(text, re.compile(r"^#+ Our own runners", re.M))

	def test_it_says_the_variable_waits_for_the_flip(self):
		section = RUNBOOK.read_text(encoding="utf-8").split("Our own runners", 1)[1]
		self.assertIn("after the flip", section)

	def test_it_does_not_sell_the_guard_as_more_than_it_is(self):
		# The guard holds main. A pull request runs its own copy of the workflow and of this test, so
		# the runbook has to name the settings that hold then.
		text = RUNBOOK.read_text(encoding="utf-8")
		self.assertIn("not a control against a pull request", text)
		self.assertIn("Allow public repositories", text)
		self.assertIn("Run workflows from fork pull requests", text)

	def test_the_rollback_turns_the_runners_off_before_going_public(self):
		text = RUNBOOK.read_text(encoding="utf-8")
		step = re.search(r"\n10\. \*\*Rollback.*?(?=\n## )", text, re.S)
		self.assertIsNotNone(step)
		self.assertIn(f"delete the `{VARIABLE}`", step.group(0))
		self.assertIn("gcloud scheduler jobs pause ci-reconcile", step.group(0))
		self.assertIn("github_repos", step.group(0))


if __name__ == "__main__":
	unittest.main()
