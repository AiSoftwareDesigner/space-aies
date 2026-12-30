# Stage 1: Build React + Vite Frontend Console
FROM node:22-alpine AS frontend-builder
WORKDIR /build/frontend
COPY ui/frontend/package*.json ./
RUN npm install --no-audit --no-fund
COPY ui/frontend/ ./
RUN npm run build

# Stage 2: Python 3.12 Control Plane & Multi-Agent Runtime
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    OPENAB_HOME=/app \
    AGUI_PORT=8090

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl iproute2 iputils-ping openssh-client procps sqlite3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY bin /app/bin
COPY ui /app/ui
COPY bots /app/bots
COPY mcp-bridge /app/mcp-bridge
COPY team /app/team
COPY scripts /app/scripts
COPY config /app/config
COPY systemd /app/systemd
COPY deploy.sh /app/deploy.sh
COPY --from=frontend-builder /build/frontend/dist /app/ui/frontend/dist

RUN mkdir -p /app/state /app/logs /app/workspace /app/rules && chmod +x /app/deploy.sh /app/scripts/*.sh

EXPOSE 8090
HEALTHCHECK --interval=20s --timeout=4s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8090/health || exit 1

CMD ["python3", "/app/ui/server.py", "--root", "/app", "--host", "0.0.0.0", "--port", "8090", "--trust-local", "serve"]
