FROM python:3.12-slim
WORKDIR /srv
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" websockets prometheus-client httpx
COPY nv_bridge ./nv_bridge
RUN useradd --system --uid 10001 app
USER app
EXPOSE 8090 9092
HEALTHCHECK --interval=10s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8090/healthz')"
CMD ["uvicorn", "nv_bridge.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8090"]
