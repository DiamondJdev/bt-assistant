# syntax=docker/dockerfile:1
# BT for firefly-pi (arm64). Build from server/: docker build --platform linux/arm64 -t bt .
# The clis stage alone is shipped first to check both CLIs on the Pi's 16K pages.

FROM node:22-bookworm-slim AS clis
# Pinned: upgrade deliberately, with new replay fixtures.
RUN npm install -g --omit=dev @anthropic-ai/claude-code@2.1.330 @openai/codex@0.175.0 \
	&& npm cache clean --force

FROM python:3.14-slim-bookworm
COPY --from=clis /usr/local/bin/node /usr/local/bin/node
COPY --from=clis /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /usr/local/bin/claude \
	&& ln -s ../lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
# uv and its download cache are mounted for the build only, so neither ships.
# BT runs the pinned claude above (cli_path), so the SDK's bundled copy goes.
RUN --mount=from=ghcr.io/astral-sh/uv:0.9,source=/uv,target=/usr/local/bin/uv \
	--mount=type=cache,target=/root/.cache/uv \
	uv sync --frozen --no-dev --no-install-project --python 3.14 \
	&& rm .venv/lib/python3.14/site-packages/claude_agent_sdk/_bundled/claude
COPY bt ./bt
COPY scripts ./scripts
RUN --mount=from=ghcr.io/astral-sh/uv:0.9,source=/uv,target=/usr/local/bin/uv \
	--mount=type=cache,target=/root/.cache/uv \
	uv sync --frozen --no-dev --python 3.14

ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER 1000:1000
CMD ["bt"]
