# Build the Upi interpreter from the vendored single-file source,
# then serve main.upi (the website) with the connector shim.
FROM gcc:14-bookworm AS build
WORKDIR /build
COPY upi.c ./
RUN cc -O2 -o upi upi.c -lm

FROM python:3.12-slim
WORKDIR /app
COPY --from=build /build/upi ./upi
COPY main.upi connector.py run.sh data.txt ./
COPY web ./web
ENV PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["sh", "run.sh"]
