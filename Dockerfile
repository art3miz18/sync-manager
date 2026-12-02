# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS ui
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    SYNC_STATE=/data SYNC_PROJECT_ROOT=/projects SYNC_STATIC=/app/web
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd -g 10001 syncmanager && useradd -u 10001 -g 10001 -M syncmanager \
    && mkdir /data /projects && chown syncmanager:syncmanager /data /projects
COPY backend/sync_manager/ ./sync_manager/
COPY --from=ui /build/dist ./web
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=20s --timeout=3s --start-period=10s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=2)"]
CMD ["uvicorn", "sync_manager.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log"]
