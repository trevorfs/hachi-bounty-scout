#!/bin/sh
# Start the connector shim, then serve the website with Upi.
set -e
cd "$(dirname "$0")"
if [ ! -x ./upi ]; then
  cc -O2 -o upi upi.c -lm
fi
python3 connector.py &
exec ./upi main.upi "${PORT:-8080}"
