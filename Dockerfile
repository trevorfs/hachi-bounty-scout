# Build the React frontend, then serve it from the stdlib Python agent.
# The built files are also committed under static/ so a Sprite can run
# `python3 agent.py` with no Node runtime.
FROM node:22-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim

WORKDIR /app

COPY agent.py ./agent.py
COPY --from=web /static ./static

ENV PORT=8080 \
    SCOUT_DB=/data/scout.db \
    PYTHONUNBUFFERED=1

RUN mkdir -p /data

EXPOSE 8080

CMD ["python3", "agent.py"]
