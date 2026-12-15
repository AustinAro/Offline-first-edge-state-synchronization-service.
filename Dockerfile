FROM python:3.12-slim

WORKDIR /app
COPY requirements-server.txt .
RUN pip install --no-cache-dir -r requirements-server.txt
COPY . .

ENV ENVIRONMENT=production
ENV PYTHONUNBUFFERED=1
ENV SYNC_TOKEN_SIGNING_KEY_FILE=/run/secrets/service_token_signing_key

RUN mkdir -p /data
RUN addgroup --system --gid 10001 appgroup \
    && adduser --system --uid 10001 --ingroup appgroup appuser \
    && chown -R appuser:appgroup /app /data
USER appuser
EXPOSE 8000

CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
