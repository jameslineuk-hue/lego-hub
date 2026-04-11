#!/bin/bash

cd "/Volumes/DevData/Lego Hub"

# Kill any existing processes on port 7680
lsof -ti:7680 | xargs kill -9 2>/dev/null

echo "Starting Lego Master Hub..."
# Ensure dependencies are installed (optional, but good practice)
# pip3 install -r requirements.txt --break-system-packages

PYTHON_BIN="python3"
if [ -d ".venv" ]; then
    PYTHON_BIN="./.venv/bin/python3"
fi

$PYTHON_BIN app.py &
sleep 2
open "http://127.0.0.1:7680/"
wait
