#!/usr/bin/env bash
# Один раз: системные пакеты для микрофона + Python-окружение
set -e
cd "$(dirname "$0")"
if ! dpkg -s portaudio19-dev >/dev/null 2>&1; then
  echo "Нужны системные пакеты для PyAudio (спросит пароль sudo):"
  sudo apt install -y portaudio19-dev python3-venv python3-dev
fi
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -r requirements.txt
# армянский офлайн-голос (Piper, ~60 МБ)
mkdir -p models
for f in hy_AM-gor-medium.onnx hy_AM-gor-medium.onnx.json; do
  [ -f "models/$f" ] || curl -fL -o "models/$f" "https://huggingface.co/davit312/piper-TTS-Armenian/resolve/main/v3/$f"
done
echo "Готово. Запуск: ./run.sh --manual"
