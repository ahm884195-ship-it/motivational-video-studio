#!/usr/bin/env bash
# Публикует публичный URL Codespace (порт 8000) в Supabase -> сайт подхватит сам.
set -u
PORT=8000
if [ -z "${CODESPACE_NAME:-}" ]; then
  echo "Не Codespace (CODESPACE_NAME пуст) — пропуск публикации."
  exit 0
fi
DOMAIN="${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
URL="https://${CODESPACE_NAME}-${PORT}.${DOMAIN}"
KEY="sb_publishable_eek6pBOvV5ivE2oahn6-Gg_S2yuc18N"
for i in 1 2 3 4 5 6 7 8 9 10; do
  CODE=$(curl -s -o /dev/null -w "%{http_code}" -m 5 "http://localhost:${PORT}/health" || echo "000")
  if [ "$CODE" = "200" ]; then
    break
  fi
  sleep 2
done
curl -s -X PATCH \
  "https://sdwzygfyrceklyyrghfi.supabase.co/rest/v1/studio_settings?id=eq.default" \
  -H "apikey: ${KEY}" \
  -H "Content-Type: application/json" \
  -H "Prefer: return=minimal" \
  -d "{\"server_url\":\"${URL}\"}"
echo "Опубликован адрес сервера: ${URL}"
