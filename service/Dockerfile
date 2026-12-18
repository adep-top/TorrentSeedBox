# TorrentSeedBox Service（Phase 1 S1 骨架；部署在 adep Agent 托管的 NAS Volume）
# 基础镜像/依赖源按 D9 实测：python:3.11-slim-bookworm + 清华 pip 源（默认 PyPI files.pythonhosted.org 在 NAS 超时）。
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PIP_NO_CACHE_DIR=1 \
    TSB_DATA_ROOT=/var/lib/torrentseedbox

WORKDIR /app

# 非 root 运行（与 Agent 挂载 Volume 的 uid/gid 10001 对齐）
RUN set -eux; \
    groupadd --gid 10001 tsb; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /var/lib/torrentseedbox --shell /usr/sbin/nologin tsb; \
    mkdir -p /var/lib/torrentseedbox/config /var/lib/torrentseedbox/cache /var/lib/torrentseedbox/exports /var/lib/torrentseedbox/data /var/lib/torrentseedbox/state; \
    chown -R 10001:10001 /var/lib/torrentseedbox

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
# Agent 构建上下文解包/转发可能保留 0700，显式保证非 root 运行用户（uid 10001）可读源码。
RUN chmod -R a+rX /app/app

USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
