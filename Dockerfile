# Python and uv versions are pinned here; packages are pinned by uv.lock.
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.10.9 /uv /usr/local/bin/uv

# git is used to look up the repo, remote and commit of each session folder.
# The host's repos are owned by another user id, so git must be told to trust them.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && git config --system --add safe.directory '*'

WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev

COPY export_agent_sessions.py ./

# Run with the project's virtualenv directly, so any --user id works.
ENTRYPOINT ["/app/.venv/bin/python", "/app/export_agent_sessions.py"]
CMD ["--out", "/out"]
