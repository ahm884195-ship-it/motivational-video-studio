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
# Публичный порт 8000 при каждом старте — чтобы сайт на телефоне подключался сам, без вкладки «Порты»
if [ -n "${CODESPACE_NAME:-}" ]; then
  for i in 1 2 3; do
    gh codespace ports visibility 8000:public -c "$CODESPACE_NAME" >/dev/null 2>&1 && break
    sleep 5
  done
fi
echo "Сервер студии запущен (порт 8000). Лог: server.log"
