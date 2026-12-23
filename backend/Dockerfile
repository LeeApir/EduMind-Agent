FROM ghcr.io/astral-sh/uv:0.6.14@sha256:3362a526af7eca2fcd8604e6a07e873fb6e4286d8837cb753503558ce1213664 AS uv
FROM node:22.22.0-bookworm-slim@sha256:dd9d21971ec4395903fa6143c2b9267d048ae01ca6d3ea96f16cb30df6187d94 AS course-engine-deps

WORKDIR /course-engine
COPY course-engine/package.json course-engine/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund --engine-strict

FROM python:3.11.11-slim-bookworm@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5

COPY --from=uv /uv /uvx /bin/
COPY --from=course-engine-deps /usr/local/bin/node /usr/local/bin/node
COPY --from=course-engine-deps /usr/local/LICENSE /usr/local/share/licenses/node/LICENSE
WORKDIR /workspace/backend
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev
COPY . .
COPY --from=course-engine-deps /course-engine/node_modules ./course-engine/node_modules
RUN node course-engine/engine.mjs check --task-engine

EXPOSE 8000
CMD ["sh", "-c", "uv run --no-dev alembic upgrade head && uv run --no-dev uvicorn app.main:app --host 0.0.0.0 --port 8000"]
