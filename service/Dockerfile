# syntax=docker/dockerfile:1
# TorrentSeedBox 镜像：两阶段构建（Vue 3 前端 + FastAPI/libtorrent 后端）。
# 依赖源默认官方源；国内网络可在构建时覆盖：
#   docker build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
#                --build-arg NPM_REGISTRY=https://registry.npmmirror.com -t torrentseedbox ./service

FROM oven/bun:1.3.14-alpine AS web-builder
ARG NPM_REGISTRY=https://registry.npmjs.org
ENV npm_config_registry=${NPM_REGISTRY}
WORKDIR /web
COPY web/package.json web/bunfig.toml ./
RUN bun install
COPY web/ ./
RUN bun run build

FROM python:3.11-slim-bookworm

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG BUILD_REF=dev
ARG BUILD_COMMIT=unknown
ARG BUILD_TIME=unknown

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_NO_CACHE_DIR=1 \
    TSB_DATA_ROOT=/var/lib/torrentseedbox \
    TSB_BUILD_REF=${BUILD_REF} \
    TSB_BUILD_COMMIT=${BUILD_COMMIT} \
    TSB_BUILD_TIME=${BUILD_TIME}

LABEL org.opencontainers.image.title="TorrentSeedBox" \
      org.opencontainers.image.description="Self-hosted BitTorrent download/seed box with catalog publishing and HTTP sharing"

WORKDIR /app

# 非 root 运行（uid/gid 10001，与 adep Agent 托管 Volume 的属主保持一致）
RUN set -eux; \
    groupadd --gid 10001 tsb; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /var/lib/torrentseedbox --shell /usr/sbin/nologin tsb; \
    mkdir -p /var/lib/torrentseedbox/config /var/lib/torrentseedbox/cache /var/lib/torrentseedbox/exports /var/lib/torrentseedbox/data /var/lib/torrentseedbox/state; \
    chown -R 10001:10001 /var/lib/torrentseedbox

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY device-assets ./device-assets
COPY --from=web-builder /web/dist ./static
# 某些构建器（如 adep classic builder）会保留 0700 权限，显式保证非 root 运行用户可读源码与前端产物。
RUN chmod -R a+rX /app/app /app/static /app/device-assets
ENV TSB_DEVICE_ASSETS_DIR=/app/device-assets

USER 10001:10001
EXPOSE 8080 6881/tcp 6881/udp
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]