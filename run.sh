#!/bin/sh
# Start the connector shim, then serve the website with Upi.
set -e
cd "$(dirname "$0")"
# Rebuild when the vendored interpreter changed (e.g. after a
# git pull inside the Sprite), not only when the binary is missing.
if [ ! -x ./upi ] || [ upi.c -nt ./upi ]; then
  cc -O2 -o upi upi.c -lm
fi
python3 connector.py &
exec ./upi main.upi "${PORT:-8080}"
