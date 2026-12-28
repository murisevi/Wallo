# Two images from one file: "dev" (the default, reloads on every change) and "prod".
FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Every dependency ships a compiled wheel: no compiler or system headers are needed.
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir --upgrade "pip>=26.2" && \
    pip install --no-cache-dir -r requirements.txt -c constraints.txt

EXPOSE 8000


# One line for each thing that the application needs, so that a new file next to them does
# not enter the images. .dockerignore has the same list.
FROM base AS code

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY scripts ./scripts
# The base data and, if there is one, the trained model.
COPY data ./data


FROM code AS prod

# The model is trained again from the user's corrections, so its folder is writable.
RUN useradd --uid 1000 --create-home wallo
RUN python -m compileall -q app alembic && mkdir -p data/models && chown -R wallo data/models
USER wallo

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --start-interval=1s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

# One worker on purpose: the IBKR rate limit and the background syncs live in memory.
# Uvicorn trusts the forwarded headers of the addresses in FORWARDED_ALLOW_IPS. Compose
# sets it to the one of nginx. Without it, only this same container is trusted.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--no-access-log"]


FROM code AS dev

ENV PYTHONDONTWRITEBYTECODE=1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]
