#!/usr/bin/env bash
# Start the Inworld TTS proxy inside its conda environment
set -e
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"
exec /home/op/miniconda3/envs/inworld-tts-proxy/bin/python main.py
