"""Bench-free tests for ``scripts/ci_merge_tested.py``, and for how ``ci.yml`` and ``ci-suites.yml`` wire it in.

The script lets a push to main skip the unit tests, F821 and eslint when its pull request's run
already passed on the very same tree. Its dangerous failure is a false ``tested=true``: a merged
tree nobody tested. So most of these cases are ways the answer must be ``false`` — main moved, the
run failed, a job was skipped, the record sits on the wrong job, a direct push, an API error — and
the wiring check holds each workflow file to its own call of the script: every job that reads the answer must be a
job whose PR result the script checks, and the two checks that must run on every push to main
(version forward, full-history secret scan) must not read it at all.

Run: python -m unittest erpnext_enhancements.tests.test_ci_merge_tested -v
"""

import importlib.util
import os
import re
import tempfile
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "ci_merge_tested.py"
CI = ROOT / ".github" / "workflows" / "ci.yml"

spec = importlib.util.spec_from_file_location("ci_merge_tested", SCRIPT)
cmt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cmt)

REPO = "o/r"
M, P1, H = "m" * 40, "p" * 40, "h" * 40
TREE, OLD_TREE = "t" * 40, "x" * 40
UNIT, F821 = "Standalone unit tests", "No undefined names (F821)"
JOBS = [UNIT, F821]


class FakeAPI:
	"""Routes the script's GETs to canned answers, the way GitHub's REST API shapes them."""

	def __init__(self, parents=(P1, H), pulls=None, runs=None, jobs=None, notes=None):
		self.commit = {"commit": {"tree": {"sha": TREE}}, "parents": [{"sha": p} for p in parents]}
		self.pulls = [{"merge_commit_sha": M, "head": {"sha": H}}] if pulls is None else pulls
		self.runs = runs or {}
		self.jobs = jobs or {}
		self.notes = notes or {}
		self.calls = []

	def __call__(self, path):
		path = path.replace(cmt.API, "")
		self.calls.append(path)
		if path == f"/repos/{REPO}/commits/{M}":
			return self.commit
		if path == f"/repos/{REPO}/commits/{M}/pulls":
			return self.pulls
		m = re.fullmatch(rf"/repos/{REPO}/actions/workflows/ci\.yml/runs\?(.*)", path)
		if m:
			query = dict(kv.split("=", 1) for kv in m.group(1).split("&"))
			assert query["event"] == "pull_request", query
			return {"workflow_runs": self.runs.get(query["head_sha"], [])}
		m = re.fullmatch(rf"/repos/{REPO}/actions/runs/(\d+)/jobs\?.*", path)
		if m:
			return {"jobs": self.jobs.get(int(m.group(1)), [])}
		m = re.fullmatch(r"/repos/o/r/check-runs/(\d+)/annotations\?per_page=100&page=(\d+)", path)
		if m:
			return self.notes.get(int(m.group(1)), []) if m.group(2) == "1" else []
		raise AssertionError(f"unexpected GET {path}")


def job(name, conclusion, check_id):
	return {
		"name": name,
		"conclusion": conclusion,
		"check_run_url": f"{cmt.API}/repos/o/r/check-runs/{check_id}",
	}


def note(tree):
	return {"title": cmt.MARKER, "message": tree + "\n"}


def fresh(**over):
	"""A merge whose PR run (id 1) passed on this exact tree."""
	kw = dict(
		runs={H: [{"id": 1, "conclusion": "success", "created_at": "2026-12-15T10:00:00Z"}]},
		jobs={1: [job(UNIT, "success", 11), job(F821, "success", 12), job("Lint JS", "success", 13)]},
		notes={11: [{"title": "Other", "message": TREE}, note(TREE)]},
	)
	kw.update(over)
	return FakeAPI(**kw)


class Decide(unittest.TestCase):
	def decide(self, api):
		return cmt.decide(api, REPO, M, "ci.yml", JOBS)

	def test_a_merge_its_pr_tested_tree_for_tree_skips(self):
		tested, reason = self.decide(fresh())
		self.assertTrue(tested, reason)

	def test_main_moved_after_the_pr_run_means_a_different_tree(self):
		tested, _ = self.decide(fresh(notes={11: [note(OLD_TREE)]}))
		self.assertFalse(tested)

	def test_a_failed_or_cancelled_run_is_no_evidence(self):
		for concl in ("failure", "cancelled", None):
			runs = {H: [{"id": 1, "conclusion": concl, "created_at": "2026-12-15T10:00:00Z"}]}
			self.assertFalse(self.decide(fresh(runs=runs))[0], concl)

	def test_a_skipped_or_missing_job_is_no_evidence(self):
		skipped = {1: [job(UNIT, "success", 11), job(F821, "skipped", 12)]}
		self.assertFalse(self.decide(fresh(jobs=skipped))[0])
		missing = {1: [job(UNIT, "success", 11)]}
		self.assertFalse(self.decide(fresh(jobs=missing))[0])

	def test_the_record_counts_only_on_the_first_named_job(self):
		self.assertFalse(self.decide(fresh(notes={12: [note(TREE)]}))[0])

	def test_any_successful_run_of_that_head_may_be_the_evidence(self):
		runs = {
			H: [
				{"id": 2, "conclusion": "success", "created_at": "2026-12-15T11:00:00Z"},
				{"id": 1, "conclusion": "success", "created_at": "2026-12-15T10:00:00Z"},
			]
		}
		jobs = {
			2: [job(UNIT, "success", 21), job(F821, "success", 22)],
			1: [job(UNIT, "success", 11), job(F821, "success", 12)],
		}
		notes = {21: [note(OLD_TREE)], 11: [note(TREE)]}
		self.assertTrue(self.decide(fresh(runs=runs, jobs=jobs, notes=notes))[0])

	def test_a_direct_push_runs_everything(self):
		tested, reason = self.decide(fresh(parents=(P1,), pulls=[]))
		self.assertFalse(tested)
		self.assertIn("direct push", reason)

	def test_the_second_parent_is_used_when_the_pulls_lookup_is_empty(self):
		self.assertTrue(self.decide(fresh(pulls=[]))[0])

	def test_a_pr_merged_elsewhere_is_not_this_push(self):
		other = [{"merge_commit_sha": "z" * 40, "head": {"sha": "q" * 40}}]
		api = fresh(pulls=other, parents=(P1,))
		self.assertFalse(self.decide(api)[0])
		self.assertFalse(any("q" * 40 in c for c in api.calls))


class Main(unittest.TestCase):
	def run_main(self, get):
		with tempfile.TemporaryDirectory() as tmp:
			out = os.path.join(tmp, "out")
			old = os.environ.get("GITHUB_OUTPUT")
			os.environ["GITHUB_OUTPUT"] = out
			try:
				rc = cmt.main(
					["--repo", REPO, "--sha", M, "--workflow", "ci.yml", "--job", UNIT, "--job", F821],
					get=get,
				)
			finally:
				if old is None:
					os.environ.pop("GITHUB_OUTPUT", None)
				else:
					os.environ["GITHUB_OUTPUT"] = old
			return rc, Path(out).read_text(encoding="utf-8")

	def test_writes_true_for_a_tested_merge(self):
		self.assertEqual(self.run_main(fresh()), (0, "tested=true\n"))

	def test_an_api_error_answers_false_and_still_exits_0(self):
		def broken(path):
			raise urllib.error.URLError("down")

		self.assertEqual(self.run_main(broken), (0, "tested=false\n"))

	def test_an_unexpected_answer_shape_answers_false(self):
		api = fresh(jobs={1: [{"name": UNIT, "conclusion": "success"}, job(F821, "success", 12)]})
		self.assertEqual(self.run_main(api), (0, "tested=false\n"))


class Wiring(unittest.TestCase):
	"""Each workflow must skip on main only what the script checked on that workflow's PR run."""

	# file -> (jobs that must read the answer, at least; jobs that must never read it)
	FILES = {
		"ci.yml": (3, ("version-sync", "secret-scan", "merge-tested")),
		"ci-suites.yml": (1, ("merge-tested",)),
	}

	@classmethod
	def setUpClass(cls):
		import yaml  # installed by an earlier step of the unit-test job

		cls.wf = {}
		for name in cls.FILES:
			jobs = yaml.safe_load((CI.parent / name).read_text(encoding="utf-8"))["jobs"]
			run = " ".join(s.get("run", "") for s in jobs["merge-tested"]["steps"])
			cls.wf[name] = (jobs, run, re.findall(r'--job "([^"]+)"', run))

	@staticmethod
	def readers(jobs):
		return [k for k, j in jobs.items() if "needs.merge-tested.outputs.tested" in str(j.get("if", ""))]

	def test_the_merge_tested_job_runs_the_script_for_its_own_workflow(self):
		for name, (jobs, run, _) in self.wf.items():
			with self.subTest(name):
				self.assertIn("scripts/ci_merge_tested.py", run)
				self.assertIn(f"--workflow {name} ", run + " ")
				self.assertEqual(jobs["merge-tested"].get("if"), "github.event_name == 'push'")

	def test_every_job_that_skips_on_main_is_checked_on_the_pr(self):
		for name, (jobs, _, named) in self.wf.items():
			with self.subTest(name):
				readers = self.readers(jobs)
				self.assertGreaterEqual(len(readers), self.FILES[name][0], readers)
				for key in readers:
					self.assertIn(jobs[key]["name"], named, key)
					self.assertIn("merge-tested", jobs[key].get("needs", []), key)
				for job_name in named:
					self.assertIn(
						job_name, [j.get("name") for j in jobs.values()], "a --job that names no job"
					)

	def test_version_forward_and_the_full_history_scan_run_on_every_push(self):
		for name, (jobs, _, _) in self.wf.items():
			for key in self.FILES[name][1]:
				self.assertIn(key, jobs, (name, key))
				self.assertNotIn(key, self.readers(jobs), (name, key))

	def test_the_first_named_job_records_the_tree_it_tested(self):
		for name, (jobs, _, named) in self.wf.items():
			with self.subTest(name):
				first = next(j for j in jobs.values() if j.get("name") == named[0])
				steps = [s for s in first["steps"] if f"title={cmt.MARKER}::" in s.get("run", "")]
				self.assertEqual(len(steps), 1)
				self.assertIn("HEAD^{tree}", steps[0]["run"])
				self.assertEqual(steps[0].get("if"), "github.event_name == 'pull_request'")


if __name__ == "__main__":
	unittest.main()
