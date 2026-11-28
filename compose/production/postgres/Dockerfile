# Postgres 17 with the pgvector extension (search by photo: products.image_search).
FROM docker.io/pgvector/pgvector:pg17

COPY ./compose/production/postgres/maintenance /usr/local/bin/maintenance
RUN chmod +x /usr/local/bin/maintenance/*
RUN mv /usr/local/bin/maintenance/* /usr/local/bin \
    && rmdir /usr/local/bin/maintenance
