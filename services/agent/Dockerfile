FROM python:3.12-slim
WORKDIR /srv
COPY pyproject.toml .
RUN pip install --no-cache-dir "pipecat-ai[deepgram,cartesia,openai,anthropic,elevenlabs,silero,websocket]>=1.18,<2" \
    fastapi "uvicorn[standard]" httpx
COPY nv_agent ./nv_agent
RUN useradd --system --uid 10001 app
USER app
EXPOSE 7860
HEALTHCHECK --interval=10s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:7860/healthz')"
CMD ["uvicorn", "nv_agent.server:app", "--host", "0.0.0.0", "--port", "7860"]
