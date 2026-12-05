# PitWall live dashboard. Free hosting: Hugging Face Spaces (Docker, private) - see README "Deploy".
# Secrets (login hash, cookie secret, F1 account) come from the host's environment, never from this image.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PORT=7860
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# Hugging Face runs containers as uid 1000; the pipeline writes to data/ and powerbi/ after sessions
RUN useradd -m -u 1000 app
COPY --chown=app pitwall/ pitwall/
COPY --chown=app powerbi/data/ powerbi/data/
COPY --chown=app powerbi/preview/ powerbi/preview/
# mined history cache + warehouse, so post-session refreshes only fetch new data (copy them in before building)
COPY --chown=app data/ data/
RUN mkdir -p f1cache && chown app /app /app/powerbi f1cache
USER app

EXPOSE 7860
HEALTHCHECK CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
CMD ["sh", "-c", "python -m uvicorn server:app --app-dir pitwall/live --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
