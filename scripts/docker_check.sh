#!/usr/bin/env bash
# Builds the image and runs the default command; writes everything to docs/evidence/docker_check.log
# (committed, so the evidence ships with the repo).
set -u
cd "$(dirname "$0")/.."
mkdir -p docs/evidence
{
  echo "== docker version"; docker version --format '{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}' 2>&1
  echo "== build"; docker build -t bondpx . 2>&1; echo "build exit: $?"
  echo "== run"; docker run --rm bondpx 2>&1 | tail -25; echo "run exit: ${PIPESTATUS[0]}"
  echo "== tests inside image (dev deps not installed; smoke only)"
  docker run --rm bondpx uv run --frozen --no-dev python -c "import bondpx,sys;print('import ok',bondpx.__name__,sys.version.split()[0])" 2>&1
} | tee docs/evidence/docker_check.log
