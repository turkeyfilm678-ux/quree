FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FLEX_DATA_DIR=/data \
    PORT=5000
WORKDIR /app/server
COPY server/requirements-web.txt /app/server/requirements-web.txt
RUN pip install --no-cache-dir -r requirements-web.txt
COPY server/ /app/server/
RUN mkdir -p /data
EXPOSE 5000
CMD ["gunicorn", "--workers", "1", "--threads", "8", "--timeout", "300", "--bind", "0.0.0.0:5000", "webapp:app"]
