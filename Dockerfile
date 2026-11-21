# 家庭 NAS 部署镜像（docs/specs/deploy-nas.md、ADR-005）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    GARMIN_DB_PATH=/data/garmin.db GARMIN_TOKEN_DIR=/data/tokens TZ=Asia/Shanghai

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

WORKDIR /app
# 先只装依赖（按 uv.lock，不装 dev 依赖），利用构建缓存
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --uid 1000 --create-home app && mkdir -p /data && chown app:app /data
USER app

VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"]
CMD ["garmin-recovery", "run", "--host", "0.0.0.0", "--port", "8000"]
