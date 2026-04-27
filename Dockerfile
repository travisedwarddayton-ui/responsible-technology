FROM python:3.12-slim

WORKDIR /app

# System deps for psycopg + falkordb client
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libpq-dev curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY src ./src

RUN pip install --no-cache-dir -e '.[dev]'

# Bring in seed data + bootstrap script + UI assets
COPY ontology ./ontology
COPY scripts ./scripts
COPY web ./web
COPY tests ./tests

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

EXPOSE 8000

CMD ["uvicorn", "vm.service.api:app", "--host", "0.0.0.0", "--port", "8000"]
