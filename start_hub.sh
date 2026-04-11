#!/bin/bash

cd "/Volumes/DevData/Lego Hub"

# Kill any existing processes on port 7680 (Lego Hub port)
echo "Stopping any existing Hub processes..."
lsof -ti:7680 | xargs kill -9 2>/dev/null

# Set the URL
URL="http://127.0.0.1:7680/"

echo "Starting Lego Master Hub in background..."
echo "Logging output to hub.log..."

# Check for virtual environment
PYTHON_BIN="python3"
if [ -d ".venv" ]; then
    echo "Found .venv, using it..."
    PYTHON_BIN="./.venv/bin/python3"
fi

# Start the server and redirect all output to hub.log
# Running in background with nohup so it stays alive
nohup $PYTHON_BIN app.py > hub.log 2>&1 &

# Wait for 2 seconds for the server to initialize
sleep 2

# Open the dashboard in the default browser
echo "Opening $URL..."
open "$URL"

echo "Hub started. Access logs with: tail -f hub.log"
