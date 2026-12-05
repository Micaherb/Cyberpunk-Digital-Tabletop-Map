FROM python:3.13-alpine
WORKDIR /app
COPY service/server.py /app/service/server.py
COPY service/location_store.py /app/service/location_store.py
COPY tools/update_mapgenie_data.py /app/tools/update_mapgenie_data.py
COPY assets/data/map-data.json /app/assets/data/map-data.json
RUN mkdir -p /data && chown -R nobody:nogroup /data /app
USER nobody
ENV DATABASE_PATH=/data/night-city.db PROJECT_ROOT=/app PORT=8000 PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=3s --start-period=120s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"
CMD ["python", "/app/service/server.py"]
