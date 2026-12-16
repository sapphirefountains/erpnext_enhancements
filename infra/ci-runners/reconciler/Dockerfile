# The reconciler's image, served by Cloud Run in the runners' own project. Rebuild it monthly for the
# base image's fixes (../README.md, "Patching"): bump the digest below and the hashes in
# requirements.txt in the same PR. Build it for linux/amd64, the only platform Cloud Run runs.
#
# The base is pinned by the digest of python:3.12-slim's multi-platform index, read from Docker Hub
# on 2026-12-15, so a rebuild installs these bytes and not whatever the tag points at that day.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY reconciler.py startup.sh ./

# Not root: the reconciler needs no privilege inside its container.
USER 65532:65532
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
CMD ["python", "/app/reconciler.py"]
