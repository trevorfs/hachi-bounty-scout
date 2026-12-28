FROM python:3.12-slim

WORKDIR /app

COPY agent.py ./agent.py
COPY static ./static

ENV PORT=8080 \
    SCOUT_DB=/data/scout.db \
    PYTHONUNBUFFERED=1

RUN mkdir -p /data

EXPOSE 8080

CMD ["python3", "agent.py"]
