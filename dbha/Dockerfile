FROM postgres:16-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends python3-venv \
 && python3 -m venv /opt/patroni \
 && /opt/patroni/bin/pip install --no-cache-dir 'patroni[etcd3]==4.0.6' psycopg2-binary==2.9.10 \
 && rm -rf /var/lib/apt/lists/*
ENV PATH="/opt/patroni/bin:${PATH}"
COPY patroni.yml /etc/patroni.yml
COPY probe.py /probe.py
COPY fixture.sql /fixture.sql
USER postgres
ENTRYPOINT ["patroni", "/etc/patroni.yml"]
