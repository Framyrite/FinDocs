FROM python:3.12-slim
WORKDIR /srv/fin/backend
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -c "from urllib.request import urlretrieve; urlretrieve(\
'https://huggingface.co/intfloat/multilingual-e5-small/resolve/ada7b62be30f82b0bc5da131b0477721c8fc14e9/tokenizer.json', '/tmp/tokenizer.json')" \
    && echo '0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39  /tmp/tokenizer.json' | sha256sum -c - \
    && mkdir -p models/multilingual-e5-small \
    && mv /tmp/tokenizer.json models/multilingual-e5-small/
COPY backend/app ./app
COPY backend/alembic ./alembic
COPY backend/alembic.ini .
COPY database /srv/fin/database
COPY deploy/stand/backend-entrypoint.sh /usr/local/bin/findocs-stand
RUN mkdir -p /var/lib/findocs/blobs \
    && chown 10001:10001 /var/lib/findocs/blobs \
    && chmod 755 /usr/local/bin/findocs-stand
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/findocs-stand"]
