FROM pgvector/pgvector:0.8.0-pg16@sha256:a132765ec351c65111b5b675928a3a0515a466a40f97277329db8b8209ad8bc9
COPY database/00_bootstrap.sql /docker-entrypoint-initdb.d/00-bootstrap.sql
COPY --chmod=644 deploy/stand/10-passwords.sh /docker-entrypoint-initdb.d/10-passwords.sh
