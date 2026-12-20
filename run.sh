#!/usr/bin/env bash
# Запуск мозга. Всё, что он пишет, ещё и сохраняется в logs/astrobot-ДАТА.log
cd "$(dirname "$0")"
[ -f .env ] && set -a && . ./.env && set +a
mkdir -p logs
LOG="logs/astrobot-$(date +%Y%m%d-%H%M%S).log"
ln -sf "$(basename "$LOG")" logs/latest.log
echo "Лог: $LOG"
.venv/bin/python -u astrobot_brain.py "$@" 2>&1 | while IFS= read -r line; do
  case "$line" in ALSA\ lib*|*[Jj]ack*|Cannot\ connect\ to\ server*) continue;; esac   # шум аудио-библиотек
  printf '%s\n' "$line"
  printf '%s %s\n' "$(date +%H:%M:%S)" "$line" >> "$LOG"
done
