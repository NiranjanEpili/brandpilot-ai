#!/bin/bash
# Brief se Video — AI Director Studio Launcher (V2)
cd "$(dirname "$0")"

PORT="${1:-8000}"

if [ -x "./venv/bin/python3" ]; then
  PYTHON_BIN="./venv/bin/python3"
elif [ -x "/opt/homebrew/bin/python3" ]; then
  PYTHON_BIN="/opt/homebrew/bin/python3"
else
  PYTHON_BIN="python3"
fi

export PYTHONUNBUFFERED=1

# Ensure edge-tts in ./venv if network is reachable (non-fatal if offline)
if ! "$PYTHON_BIN" -c "import edge_tts" >/dev/null 2>&1; then
  if [ -x "./venv/bin/pip" ]; then
    ./venv/bin/pip install --disable-pip-version-check --timeout 3 --retries 0 -q edge-tts >/dev/null 2>&1 || true
  fi
fi

FFMPEG_PATH="$(command -v ffmpeg || ([ -x /opt/homebrew/bin/ffmpeg ] && echo /opt/homebrew/bin/ffmpeg) || echo missing)"
YTDLP_PATH="$(command -v yt-dlp || ([ -x /opt/homebrew/bin/yt-dlp ] && echo /opt/homebrew/bin/yt-dlp) || echo missing)"

TTS_STATUS="unknown"
if "$PYTHON_BIN" -c "import edge_tts" >/dev/null 2>&1; then
  TTS_STATUS="Edge Neural TTS + macOS Siri/Native fallback"
elif [ -x "/usr/bin/say" ] || command -v say >/dev/null 2>&1; then
  TTS_STATUS="macOS Siri/Native say + warm vocal EQ (edge-tts offline/not installed)"
else
  TTS_STATUS="FFmpeg fallback"
fi

echo "======================================================="
echo "🎬 Brief se Video — AI Director Studio V2"
echo "🐍 Python:   $($PYTHON_BIN --version 2>&1)"
echo "🎞️  FFmpeg:   ${FFMPEG_PATH}"
echo "📥 yt-dlp:   ${YTDLP_PATH}"
echo "🎙️  TTS:      ${TTS_STATUS}"
echo "👉 Studio:   http://localhost:${PORT}"
echo "======================================================="

exec "$PYTHON_BIN" server.py "$PORT"
