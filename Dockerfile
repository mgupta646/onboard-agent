FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY onboard_agent ./onboard_agent
RUN pip install . && useradd --create-home --uid 10001 app
COPY data ./data
RUN chown -R app /app
USER app

ENV ONBOARD_CUSTOMERS_DIR=/app/data/customers ONBOARD_PROVIDER=offline
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "onboard_agent.api:app", "--host", "0.0.0.0", "--port", "8000"]
