# The reconciler's image, served by Cloud Run in the runners' own project. Rebuild it monthly for the
# base image's fixes (../README.md, "Patching"): a rebuild changes nothing else.
FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY reconciler.py startup.sh ./

# Not root: the reconciler needs no privilege inside its container.
USER 65532:65532
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
CMD ["python", "/app/reconciler.py"]
