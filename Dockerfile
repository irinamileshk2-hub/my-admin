FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -m app && mkdir /data && chown 10001:10001 /data
COPY app ./app
COPY tests ./tests
COPY scripts/publish-public.sh ./scripts/publish-public.sh
COPY scripts/vps-audit.py ./scripts/vps-audit.py
COPY scripts/remove-legacy.py scripts/prepare-production.sh scripts/watch-health.sh scripts/backup.sh ./scripts/
USER 10001
EXPOSE 8080
CMD ["uvicorn","app.main:create_app","--factory","--host","0.0.0.0","--port","8080","--workers","1","--no-access-log"]
