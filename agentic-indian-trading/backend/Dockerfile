# Build from the project root:  docker build -f backend/Dockerfile -t agentic-indian-trading-backend .
# Layout inside the image mirrors the repo so app/config.py's ROOT (= /srv/ait) finds data/, universe/, .secrets/.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Kolkata
WORKDIR /srv/ait/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ .
COPY universe/ /srv/ait/universe/
RUN useradd -m app && mkdir -p /srv/ait/data /srv/ait/.secrets && chown -R app /srv/ait
USER app
VOLUME ["/srv/ait/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
