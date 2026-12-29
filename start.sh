#!/usr/bin/env bash
# Запуск сервера студии внутри Codespace. Вызывается автоматически при старте Codespace.
set -u
cd "$(dirname "$0")"
if [ -f server.pid ]; then
  OLD=$(cat server.pid 2>/dev/null || true)
  if [ -n "${OLD:-}" ]; then
    kill "$OLD" 2>/dev/null || true
    sleep 1
  fi
fi
nohup python3 server.py > server.log 2>&1 &
echo $! > server.pid
sleep 2
bash push_url.sh
echo "Сервер студии запущен (порт 8000). Лог: server.log"
