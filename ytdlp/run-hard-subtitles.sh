#!/bin/bash
# ytdlp 硬字幕一键跑法（Linux 适配）：不用每次设环境变量、不用记 venv 路径。
# 用法：./run-hard-subtitles.sh 视频.mp4 --out-dir 输出目录 [--probe] [--asr-language zh]
set -e
SKILL_DIR="$(cd "$(dirname "$0")" && pwd)"
export YTDLP_SHERPA_BIN_DIR="${YTDLP_SHERPA_BIN_DIR:-$HOME/workspace/.sherpa-onnx}"
exec "$HOME/workspace/.venv-ytdlp/bin/python" "$SKILL_DIR/scripts/hard_subtitles.py" "$@"
