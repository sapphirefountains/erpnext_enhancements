#!/bin/sh
# The app deploy, for app-deploy-test and app-deploy-prod: what the one step of
# infra/cloudbuild-deploy.yaml runs (v1.883.1), as `sh /workspace/infra/deploy/cloudbuild_deploy.sh`
# in the google/cloud-sdk image. What the deploy does on the VM and why (the locks, bench-run, the
# backup, the prod pin, bench-run 2, reading GitHub once the repository is private) is in that
# file's top-level comments. The notes here belong to one section of this script each.
#
# Why a file. This script was the step's `- |` argument until v1.883.1, and Cloud Build refuses a
# build whose step has an argument longer than 10,000 characters: v1.880.0 took it past that and every
# deploy from main was refused until v1.880.2 moved its notes out. The argument is now this path.
#
# Which copy runs. Both deploy triggers are push triggers on the Cloud Build GitHub connection. Cloud
# Build checks the build's own commit, $COMMIT_SHA, out into /workspace, the commit it also reads
# infra/cloudbuild-deploy.yaml from. So a build runs the copy of this script that was reviewed with
# that commit, and a prod build that waited for approval runs its own commit's copy, not main's.
#
# What it reads from Cloud Build. Cloud Build substitutes nothing in this file. Each substitution the
# script reads arrives as an environment variable of the same name, from the step's `env:` list:
# COMMIT_SHA, TRIGGER_NAME, LOCATION, _TARGET, _VM_NAME, _VM_ZONE and _ALLOW_SKIP. DEPLOY_SSH_KEY comes
# from `secretEnv:`. A name read here but missing from `env:` would be blank, and a blank _TARGET
# deploys prod unpinned, so tests/test_pre_migrate_backup.py holds the two lists equal. A variable
# here is `$NAME`. Cloud Build's escape, a doubled dollar sign, is the shell's process id in a file.
# The markers around "prod pin" and "vm probe" are read by those tests; keep them.
set -e
# prod pin: begin
# The read token is minted for this trigger's own repository (infra/cloudbuild-deploy.yaml, "Reading
# GitHub"), one step at a time. A step that fails is named, and its tool's own error stays in the log
# above that line, because none of these errors holds a token. printf is the shell's own, so neither
# token is ever an argument of a program, and the connection's answer is never printed.
APP_REPO=https://github.com/sapphirefountains/erpnext_enhancements.git
PIN=""
GH_TOKEN=""
if [ "$_TARGET" = "prod" ]; then
  PIN="$COMMIT_SHA"
  if [ "${#PIN}" != 40 ] || ! printf '%s' "$PIN" | grep -Eqx '[0-9a-f]{40}'; then
    echo "❌  this prod build names no full commit (COMMIT_SHA='$PIN'), so it cannot be pinned; start it from the app-deploy-prod trigger. Nothing was changed."
    exit 1
  fi
  no_token() {
    echo "❌  could not get a read token for this trigger's repository, so the tip of main cannot be read: $1. Nothing was changed; run app-deploy-prod again, and if it fails the same way see infra/docs/private-repo.md, \"If the token path breaks\"."
    exit 1
  }
  REPO_RES=$(gcloud builds triggers describe "$TRIGGER_NAME" --region="$LOCATION" \
    --format='value(repositoryEventConfig.repository)') ||
    no_token "reading the trigger's repository (gcloud builds triggers describe $TRIGGER_NAME) failed"
  [ -n "$REPO_RES" ] ||
    no_token "the trigger $TRIGGER_NAME names no repository of the Cloud Build GitHub connection"
  # `A && B || C` on purpose: no_token runs when gcloud fails and when it prints nothing.
  # shellcheck disable=SC2015
  ACCESS=$(gcloud auth print-access-token) && [ -n "$ACCESS" ] ||
    no_token "asking gcloud for this build's access token (gcloud auth print-access-token) failed"
  ANSWER=$(printf 'header = "Authorization: Bearer %s"\n' "$ACCESS" |
    curl -fsS -X POST -H 'Content-Type: application/json' -d '{}' --config - \
      "https://cloudbuild.googleapis.com/v2/$REPO_RES:accessReadToken") ||
    no_token "asking the Cloud Build GitHub connection for a read token (accessReadToken for $REPO_RES) failed"
  ACCESS=""
  # Read with sed, never python3: the build image (google/cloud-sdk:latest) has no python3 on its
  # PATH, since gcloud runs on a Python of its own, and the first approved prod build stopped right
  # here on "python3: not found" (v1.927.2). The answer is JSON holding one "token" string; the
  # shape check below refuses anything else, so a reply this cannot read is a refusal, not a guess.
  GH_TOKEN=$(printf '%s' "$ANSWER" | tr -d '\r\n' |
    sed -n 's/.*"token"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p') ||
    no_token "reading the read token out of the connection's answer failed"
  ANSWER=""
  case "$GH_TOKEN" in
    "" | *[!A-Za-z0-9._~+/=-]*) no_token "the connection's answer held no token of the expected shape" ;;
  esac
  GH_AUTH=$(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')
  TIP=$(GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader \
    GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $GH_AUTH" git ls-remote "$APP_REPO" refs/heads/main | cut -c1-40)
  GH_AUTH=""
  if [ -z "$TIP" ]; then
    echo "❌  could not read the tip of main from $APP_REPO with the read token (git's own error is above), so this build cannot tell whether $PIN is still the newest. Nothing was changed; run app-deploy-prod again, and if it fails the same way see infra/docs/private-repo.md, \"If the token path breaks\"."
    exit 1
  fi
  if [ "$TIP" != "$PIN" ]; then
    echo "❌  this build is for $PIN, but main is now at $TIP: a newer commit is on main; approve the newest waiting build instead (the one whose SHORT_SHA is $(printf '%s' "$TIP" | cut -c1-7)). Nothing was changed."
    exit 1
  fi
  echo "📌  $PIN is the tip of main; this build deploys it, and checks again on the VM and after the restart"
elif [ -n "$_TARGET" ]; then
  echo "❌  _TARGET must be prod or blank, not '$_TARGET'. Nothing was changed."
  exit 1
fi
# prod pin: end

mkdir -p /root/.ssh && chmod 700 /root/.ssh
echo "$DEPLOY_SSH_KEY" > /root/.ssh/id_rsa
chmod 600 /root/.ssh/id_rsa
ssh-keygen -y -f /root/.ssh/id_rsa > /root/.ssh/id_rsa.pub 2>/dev/null

VM="$_VM_NAME"
ZONE="$_VM_ZONE"
STATUS=$(gcloud compute instances describe "$VM" --zone="$ZONE" \
  --format="value(status)" 2>/dev/null || echo "NOT_FOUND")

if [ "$STATUS" != "RUNNING" ]; then
  if [ "$_ALLOW_SKIP" = "true" ]; then
    echo "⚠️  $VM is $STATUS — skipping"
    exit 0
  else
    echo "❌  $VM is $STATUS — aborting"
    exit 1
  fi
fi

# vm probe: begin
# Which bench-run the VM has, asked in a session of its own that sends nothing, on prod builds only.
# bench-run 2 checks main against $PIN itself, after its fetch and under the bench's lock, so a VM that
# has it gets neither the VM's own check of main nor the read token that check needs. A VM on
# bench-run 1, or with none, gets both (VM_CHECK). An answer that cannot be read is a refusal with
# nothing changed, never a guess either way.
VM_CHECK=""
if [ -n "$PIN" ]; then
  BENCH_RUN_AT=$(gcloud compute ssh deploy@"$VM" \
    --zone="$ZONE" \
    --ssh-key-file=/root/.ssh/id_rsa \
    --tunnel-through-iap \
    --command='if [ ! -x /usr/local/lib/sapphire-deploy/bench-run ]; then echo bench-run=none; elif grep -Eqx "readonly BENCH_RUN_VERSION=([2-9]|[1-9][0-9]+)" /usr/local/lib/sapphire-deploy/bench-run; then echo bench-run=2+; else echo bench-run=1; fi' \
    < /dev/null) || BENCH_RUN_AT=""
  case "$BENCH_RUN_AT" in
    *bench-run=2+*)
      GH_TOKEN=""
      echo "📌  $VM has bench-run 2 or later, which checks main against $PIN itself after its fetch: this build sends the VM no token" ;;
    *bench-run=1* | *bench-run=none*)
      VM_CHECK="$PIN"
      echo "📌  $VM has no bench-run 2, so it checks main itself before the deploy, with the read token this build sends it" ;;
    *)
      echo "❌  could not ask $VM which bench-run it has, so this build cannot tell whether the VM needs the read token. Nothing was changed; run app-deploy-prod again."
      exit 1 ;;
  esac
fi
# vm probe: end

# The deploy's ssh session. The read token goes as its one line of standard input, for the VM's own
# check of main, only where that check runs (VM_CHECK). A TEST build, and a VM on bench-run 2, get
# nothing. The remote command is one string, expanded here: `$NAME` is this script's value, and
# `\$NAME` reaches the VM's shell as `$NAME`.
echo "🚀 Deploying to $VM"
{ if [ -n "$VM_CHECK" ]; then printf '%s\n' "$GH_TOKEN"; fi; } | gcloud compute ssh deploy@"$VM" \
  --zone="$ZONE" \
  --ssh-key-file=/root/.ssh/id_rsa \
  --tunnel-through-iap \
  --command="exec 9>>\$HOME/.frappe-bench-deploy.lock && \
    flock --verbose -w 900 9 && \
    if [ -n '$VM_CHECK' ]; then VMTIP= && \
    if IFS= read -r T; then A=\$(printf 'x-access-token:%s' \"\$T\" | base64 | tr -d '\n') && \
    VMTIP=\$(GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0=\"AUTHORIZATION: basic \$A\" git ls-remote $APP_REPO refs/heads/main | cut -c1-40); fi; \
    unset T A; \
    if [ -z \"\$VMTIP\" ]; then \
    echo 'could not read the tip of main from GitHub on this VM with the read token this build sent (none arrived, GitHub refused it, or GitHub could not be reached), so it is not known whether $PIN is still the newest commit. Nothing was changed; run app-deploy-prod again, and if it fails the same way see infra/docs/private-repo.md, \"If the token path breaks\".' >&2; exit 3; fi; \
    if [ \"\$VMTIP\" != '$PIN' ]; then \
    echo \"main has moved past $PIN to \$VMTIP while this build waited for the deploy lock: a newer commit is on main; approve the newest waiting build instead (the one whose SHORT_SHA matches the tip of main). Nothing was changed.\" >&2; exit 3; fi; fi && \
    if [ -x /usr/local/lib/sapphire-deploy/bench-run ]; then \
    if sudo -n -l /bin/bash >/dev/null 2>&1; then \
    echo 'WARNING: deploy can still sudo a root shell on this VM, so the narrow sudo rules are not in force (infra/docs/deploy-sudo.md)' >&2; fi && \
    if id -nG | tr ' ' '\n' | grep -qxE 'docker|lxd|disk'; then \
    echo 'WARNING: deploy is in docker, lxd or disk, which reach root without sudo (infra/docs/deploy-sudo.md)' >&2; fi && \
    PINNED= && \
    if [ -n '$PIN' ] && grep -Eqx 'readonly BENCH_RUN_VERSION=([2-9]|[1-9][0-9]+)' /usr/local/lib/sapphire-deploy/bench-run; then \
    PINNED='$PIN'; elif [ -n '$PIN' ]; then \
    echo 'NOTE: bench-run on this VM does not declare version 2 or later, so this deploy sends it no commit: a commit merged while it waits for the bench lock would still be installed, and only the check after the restart would see it (infra/docs/deploy-sudo.md)' >&2; fi && \
    sudo -n -u frappe /usr/local/lib/sapphire-deploy/bench-run deploy \${PINNED:+\"\$PINNED\"}; else \
    sudo -u frappe bash -c 'cd /home/frappe/frappe-bench && \
    export PATH=\$PATH:/home/frappe/.local/bin && \
    exec 9>>.deploy.lock && \
    flock --verbose -w 900 9 && \
    git -C apps/erpnext_enhancements fetch upstream main 9>&- && \
    git -C apps/erpnext_enhancements checkout FETCH_HEAD -- infra/bench_update.sh 9>&- && \
    bash apps/erpnext_enhancements/infra/bench_update.sh redis 9>&- && \
    bash apps/erpnext_enhancements/infra/bench_update.sh backup 9>&- && \
    git -C apps/erpnext_enhancements reset --hard FETCH_HEAD 9>&- && \
    bench --site all migrate 9>&- && \
    bench build 9>&- && \
    redis-cli -p 13000 FLUSHDB 9>&- && \
    redis-cli -p 11000 FLUSHDB 9>&-'; fi && \
    sudo systemctl restart frappe-bench && \
    if [ -n '$PIN' ]; then \
    if [ -x /usr/local/lib/sapphire-deploy/bench-run ]; then \
    NOW=\$(sudo -n -u frappe /usr/local/lib/sapphire-deploy/bench-run state 2>/dev/null | grep -Eo '\"app_commit\":\"[0-9a-f]{40}\"' | grep -Eo '[0-9a-f]{40}' | head -n 1) && \
    if [ -z \"\$NOW\" ]; then \
    echo \"COULD NOT CHECK THE DEPLOYED COMMIT: bench-run state did not say which commit prod now runs, so it is not known whether that is $PIN, the commit that was approved. Check prod against TEST now (infra/WORKFLOW.md, Approving a prod deploy).\" >&2 && exit 4; fi && \
    if [ \"\$NOW\" != '$PIN' ]; then \
    echo \"DEPLOYED THE WRONG COMMIT: prod now runs '\$NOW', not $PIN, the commit that was approved. A commit merged while this build waited for the bench's lock, or the code did not move. Check prod against TEST now (infra/WORKFLOW.md, Approving a prod deploy).\" >&2 && exit 4; fi && \
    echo 'prod now runs $PIN, the commit that was approved' >&2; else \
    echo 'WARNING: there is no bench-run on this VM, so the commit prod now runs was not checked against $PIN' >&2; fi; fi && \
    exec 9>&-"
echo "✅  $VM updated"
