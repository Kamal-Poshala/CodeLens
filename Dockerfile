# syntax=docker/dockerfile:1

# ---- build: turn the project and its dependencies into wheels -------------
FROM python:3.13-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir --upgrade pip \
 && pip wheel --no-cache-dir --wheel-dir /wheels ".[postgres]"

# ---- runtime: no compilers, no source tree, non-root user -----------------
FROM python:3.13-slim

# git is needed to clone repositories that are analyzed from a URL
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 codelens
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels "codelens[postgres]" \
 && rm -rf /wheels

USER codelens
WORKDIR /home/codelens
RUN mkdir -p data

ENV PYTHONUNBUFFERED=1 \
    CODELENS_DATABASE_URL=sqlite:////home/codelens/data/codelens.db

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"

CMD ["codelens", "serve", "--host", "0.0.0.0", "--port", "8000"]
