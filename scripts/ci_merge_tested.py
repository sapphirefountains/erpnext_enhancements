#!/usr/bin/env python3
"""Did this push to main land a tree that its pull request's CI run already tested?

CI on a push to main used to re-run every check on the merged tree. On the deploy branch that
re-run is the only check of the tree that resulted, because a PR's run tests the PR merged
into main *as main stood then* (`.github/workflows/ci.yml`'s header says why that matters).
But when main has not moved since that run, the merge is the same tree, file for file, and the
re-run repeats a test that already passed. Measured over 2026-12-01..14: 88 of 91 merges were
that case. Once the repository is private, each repeat costs about $0.07 of a $12 monthly
allowance (v1.927.1, `infra/docs/private-repo.md`).

So the PR run records what it tested and the push run compares. The PR's unit-test job prints
the tree it checked out as a notice annotation titled "Tested tree", and this script, run by
the `merge-tested` job on a push to main:

1. reads the pushed commit's tree;
2. finds the pull request the push merged (`commits/<sha>/pulls`, and the merge commit's second
   parent);
3. walks that head's completed `pull_request` runs of the same workflow, newest first, to the
   newest one whose first `--job` carries a "Tested tree" annotation naming exactly the pushed
   tree;
4. answers `tested=true` only if that run **succeeded** and every job named by `--job`
   **succeeded** in it (not skipped). A newer run that recorded the same tree and then failed
   outranks an older one that passed.

Anything else answers `tested=false`, and so does every failure on the way: an API error, an
answer of an unexpected shape, a direct push, a squash with no PR, a PR run that predates the
annotation, a tree that differs because main moved. The jobs that read the answer run when it is
not `true`, so the error direction is always "tests run", never "tests skipped". The script exits
0 in every case except bad arguments, so a GitHub API hiccup costs one unit-test run, not a red X
on main.

What it does NOT decide: the version-forward check and the full-history secret scan run on
every push to main whatever this says. The first compares against the commit the push replaced,
which a PR run cannot see; the second is the backstop for what a PR range cannot see.

Needs a token with `contents`, `actions`, `checks` and `pull-requests` read (GH_TOKEN or
GITHUB_TOKEN). Uses only the standard library, so ubuntu-slim's own python3 runs it with no
setup step.

Run: python3 scripts/ci_merge_tested.py --repo OWNER/NAME --sha SHA --workflow ci.yml \
	--job "Standalone unit tests" --job "No undefined names (F821)"
Tests: erpnext_enhancements/tests/test_ci_merge_tested.py
"""

import argparse
import json
import os
import sys
import urllib.request

MARKER = "Tested tree"
API = os.environ.get("GITHUB_API_URL", "https://api.github.com")
PAGES = 10  # a cap on every paginated read, so a runaway answer cannot loop


def http_get(path):
	"""GET one API path (or a full API URL) and return the decoded JSON."""
	url = path if path.startswith("http") else API + path
	token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
	req = urllib.request.Request(url)
	req.add_header("Accept", "application/vnd.github+json")
	req.add_header("X-GitHub-Api-Version", "2022-11-28")
	if token:
		req.add_header("Authorization", "Bearer " + token)
	with urllib.request.urlopen(req, timeout=30) as resp:
		return json.loads(resp.read().decode("utf-8"))


def merged_heads(get, repo, sha, commit):
	"""The PR head commits this push merged: the PR whose merge commit is `sha`, then parent 2."""
	heads = []
	for pr in get(f"/repos/{repo}/commits/{sha}/pulls") or []:
		head = (pr.get("head") or {}).get("sha")
		if pr.get("merge_commit_sha") == sha and head and head not in heads:
			heads.append(head)
	parents = [p.get("sha") for p in commit.get("parents") or []]
	if len(parents) == 2 and parents[1] and parents[1] not in heads:
		heads.append(parents[1])
	return heads


def annotations(get, check_run_url):
	out = []
	for page in range(1, PAGES + 1):
		batch = get(f"{check_run_url}/annotations?per_page=100&page={page}") or []
		out.extend(batch)
		if len(batch) < 100:
			break
	return out


def tested_by(get, repo, workflow, head, jobs, tree):
	"""The URL of the newest completed PR run of `workflow` for `head` that recorded `tree`, if that
	run and every named job in it succeeded; else None. Only the newest record counts: a run that
	passed is no evidence once a later run of the same head tested the same tree and failed."""
	runs = (
		get(f"/repos/{repo}/actions/workflows/{workflow}/runs?event=pull_request&head_sha={head}&per_page=50")
		or {}
	).get("workflow_runs") or []
	for run in sorted(runs, key=lambda r: r.get("created_at") or "", reverse=True):
		if not run.get("conclusion"):
			continue  # still running (GitHub sets a conclusion only on completion)
		found = (get(f"/repos/{repo}/actions/runs/{run['id']}/jobs?per_page=100") or {}).get("jobs") or []
		by_name = {j.get("name"): j for j in found}
		first = by_name.get(jobs[0]) or {}
		if not first.get("check_run_url"):
			continue  # the recording job never ran, so this run recorded no tree
		if not any(
			ann.get("title") == MARKER and (ann.get("message") or "").strip() == tree
			for ann in annotations(get, first["check_run_url"])
		):
			continue  # it tested another tree (main moved since) or predates the record
		if run.get("conclusion") != "success":
			return None
		if any((by_name.get(name) or {}).get("conclusion") != "success" for name in jobs):
			return None
		return run.get("html_url") or str(run["id"])
	return None


def decide(get, repo, sha, workflow, jobs):
	"""(tested, reason). Raises on API errors; main() turns that into tested=False."""
	commit = get(f"/repos/{repo}/commits/{sha}")
	tree = ((commit.get("commit") or {}).get("tree") or {}).get("sha")
	if not tree:
		return False, f"could not read the tree of {sha}"
	heads = merged_heads(get, repo, sha, commit)
	if not heads:
		return False, f"{sha[:12]} merged no pull request (a direct push): running everything"
	for head in heads:
		url = tested_by(get, repo, workflow, head, jobs, tree)
		if url:
			return True, f"tree {tree[:12]} of {sha[:12]} passed on its pull request's run {url}"
	return False, (
		f"no pull_request run of {workflow} for {', '.join(h[:12] for h in heads)} passed on tree "
		f"{tree[:12]} (main moved after that run, the run predates the record, or the newest run of "
		"this tree failed): running everything"
	)


def main(argv=None, get=http_get):
	ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	ap.add_argument("--repo", required=True)
	ap.add_argument("--sha", required=True)
	ap.add_argument("--workflow", required=True, help="the workflow file name, e.g. ci.yml")
	ap.add_argument(
		"--job",
		action="append",
		required=True,
		help="a job that must have passed; the first carries the record",
	)
	args = ap.parse_args(argv)
	try:
		tested, reason = decide(get, args.repo, args.sha, args.workflow, args.job)
	except Exception as exc:
		# Every failure answers "run the tests" and exits 0. A list of exception types missed real
		# ones: an error object where a list was expected raises AttributeError, and a dropped
		# connection raises http.client.IncompleteRead, which is no OSError. Each would have turned
		# this job red on main.
		tested, reason = False, f"could not check ({type(exc).__name__}): running everything"
	line = f"tested={'true' if tested else 'false'}"
	out = os.environ.get("GITHUB_OUTPUT")
	if out:
		with open(out, "a", encoding="utf-8") as fh:
			fh.write(line + "\n")
	print(line)
	print(f"::notice title=Merge already tested?::{reason}")
	return 0


if __name__ == "__main__":
	sys.exit(main())
