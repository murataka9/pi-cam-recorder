#!/bin/bash
set -e

echo "=== Installing system packages via apt ==="
sudo apt update
sudo apt install -y \
    python3-flask \
    python3-opencv \
    python3-pil \
    python3-apscheduler

echo ""
echo "=== Creating venv with system site-packages ==="
python3 -m venv --system-site-packages .venv

echo ""
echo "=== Done ==="
echo "Activate with: source .venv/bin/activate"
echo "Run with:      python app.py"
