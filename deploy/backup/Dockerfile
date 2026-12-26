FROM python:3.12-slim-trixie
WORKDIR /srv/fin/backend
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client restic \
    && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY database/00_bootstrap.sql /srv/fin/database/00_bootstrap.sql
USER 10001:10001
ENTRYPOINT ["python", "-m", "app.admin"]
CMD ["--help"]
