FROM python:3.11-slim
WORKDIR /app
COPY ingest_air.py .
RUN pip install requests
CMD ["python", "ingest_air.py"]