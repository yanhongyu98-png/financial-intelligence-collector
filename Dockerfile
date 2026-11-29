FROM python:3.11-slim
WORKDIR /app
COPY fincollect /app/fincollect
COPY config /app/config
RUN useradd --create-home --uid 10001 collector && mkdir /data && chown collector:collector /data
USER collector
ENTRYPOINT ["python", "-m", "fincollect", "--db", "/data/collector.sqlite3"]
CMD ["collect", "--out", "/data/latest"]
