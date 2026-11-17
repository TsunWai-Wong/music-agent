# Image for skill scripts. See docs/sandbox.md.
# Build from the repo root:
#   docker build -f infra/sandbox/Dockerfile -t agent-sandbox:latest .
FROM python:3.12.16-slim-trixie

# Install the inline (PEP 723) packages of every skill script. uv and the
# scripts are mounted for this step only, so neither stays in the image.
# Bytecode is compiled now, since the root is read-only at run time.
RUN --mount=type=bind,source=skills,target=/skills \
    --mount=from=ghcr.io/astral-sh/uv:0.11.28,source=/uv,target=/bin/uv \
    grep -l '^# /// script' /skills/*/scripts/*.py \
    | sed 's/^/-r /' \
    | xargs -r uv pip install --system --no-cache --compile-bytecode

COPY --chmod=755 infra/sandbox/job-init /usr/local/bin/job-init
ENTRYPOINT ["job-init"]
