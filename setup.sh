#!/bin/bash
# One-time setup: a private Python for the camera AI, and the YOLOX person-detector model.
set -euo pipefail
cd "$(dirname "$0")"
python3 -m venv .venv
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet numpy opencv-python-headless
mkdir -p models
[ -f models/yolox_2022nov.onnx ] || curl -L -o models/yolox_2022nov.onnx \
  https://github.com/opencv/opencv_zoo/raw/main/models/object_detection_yolox/object_detection_yolox_2022nov.onnx
echo "Ready. Start it with ./launch.sh (or try the no-hardware demo: python3 demo/demo_server.py)"
