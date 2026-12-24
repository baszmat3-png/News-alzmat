FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
COPY server.py /app/server.py
USER nobody
CMD ["python", "-u", "/app/server.py"]
