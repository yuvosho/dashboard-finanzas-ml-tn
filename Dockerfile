FROM python:3.12-slim

WORKDIR /app

# Dependencias del sistema para psycopg2
RUN apt-get update && apt-get install -y --no-install-recommends gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
RUN pip install --no-cache-dir \
    "fastapi>=0.115" "uvicorn[standard]>=0.30" "sqlalchemy>=2.0" "aiosqlite>=0.20" \
    "asyncpg>=0.29" "psycopg2-binary>=2.9" "pydantic>=2.7" "pydantic-settings>=2.3" \
    "httpx>=0.27" "apscheduler>=3.10" "slowapi>=0.1.9" "openpyxl>=3.1"

COPY app ./app
COPY static ./static

EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
