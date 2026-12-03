# voiceplayground: FastAPI backend + built React frontend in one image.
#   az acr build -r <registry> -t voiceplayground:<tag> .
# Runtime config comes from environment variables (see .env / README "Deploy to Azure");
# Supply config/engines.yaml with endpoints and environment-variable references.
# A clean checkout falls back to the configuration template.

FROM node:22-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
# Speech SDK (Linux) needs OpenSSL 3, ALSA (loaded even with push streams) and CA certificates
RUN apt-get update \
 && apt-get install -y --no-install-recommends libssl3 libasound2 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY backend/pyproject.toml backend/uv.lock backend/
RUN cd backend && uv sync --frozen --no-dev --extra entra --extra voice --no-install-project
COPY backend/app backend/app
COPY config config
COPY samples samples
COPY --from=frontend /src/frontend/dist frontend/dist
RUN if [ ! -f config/engines.yaml ]; then cp config/engines.example.yaml config/engines.yaml; fi \
 && test -f config/engines.yaml && test -f frontend/dist/index.html

ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PLAYGROUND_DATA=/data PLAYGROUND_MOCK=0
RUN mkdir -p /data && useradd -r -u 10001 app && chown app /data
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--app-dir", "/app/backend", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--ws-ping-interval", "20"]
