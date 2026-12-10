FROM python:3.12-slim
WORKDIR /srv
COPY pyproject.toml .
RUN pip install --no-cache-dir fastapi "uvicorn[standard]" python-multipart
COPY nv_dispatch ./nv_dispatch
ENV DSP_DB_PATH=/data/dispatch.db
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8080/health')"
CMD ["uvicorn", "nv_dispatch.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
