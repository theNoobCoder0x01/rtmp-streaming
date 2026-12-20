#!/bin/bash
set -euo pipefail

# --- Services -----------------------------------------------------------------
# Check the config first so a bad setup stops the container instead of
# leaving it running without nginx.
nginx -t
nginx

# Start the Python server
python3 /usr/local/server.py &

# Keep the container running
tail -f /dev/null
