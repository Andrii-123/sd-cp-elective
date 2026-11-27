FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir requests pandas psycopg2-binary python-dotenv flask
COPY ingest_air.py .
EXPOSE 8000
CMD ["python", "ingest_air.py"]