#!/usr/bin/env bash
# Компилирует и прошивает astrobot_uno на Arduino Uno.
# ./flash.sh            — порт ищется сам
# ./flash.sh /dev/ttyUSB0
set -e
cd "$(dirname "$0")"
CLI="${ARDUINO_CLI:-$(command -v arduino-cli || echo /home/pc/Downloads/arduino-ide_nightly-20250713_Linux_64bit/resources/app/lib/backend/resources/arduino-cli)}"
PORT="${1:-$(ls /dev/ttyACM* /dev/ttyUSB* 2>/dev/null | head -1)}"
[ -z "$PORT" ] && { echo "Uno не найден. Подключите USB и проверьте: ls /dev/ttyACM* /dev/ttyUSB*"; exit 1; }
"$CLI" compile -b arduino:avr:uno astrobot_uno
"$CLI" upload  -b arduino:avr:uno -p "$PORT" astrobot_uno
echo "Прошито на $PORT. Проверка: ./run.sh --manual --port $PORT"
