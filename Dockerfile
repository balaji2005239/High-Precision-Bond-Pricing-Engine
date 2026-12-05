# Reproducible image: exact Python minor, dependencies from the frozen uv.lock (hash-pinned).
# Pinned by digest (the reference Docker resolved and built from on 2026-12-04; multi-arch index).
FROM python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0

RUN pip install --no-cache-dir uv==0.13.8
ENV PATH="/app/.venv/bin:$PATH" UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --extra api --no-install-project

COPY src ./src
COPY data ./data
RUN uv sync --frozen --no-dev --extra api

EXPOSE 8000
# UI:  docker run --rm -p 8000:8000 bondpx bondpx serve --host 0.0.0.0

# Default: price the sample portfolio, print results, run the demos. Under a minute.
CMD ["bondpx", "run", "--data", "data/samples"]
