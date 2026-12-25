#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  cp .env.example .env
  echo "تم إنشاء .env. افتحه وغيّر ADMIN_PASSWORD ثم أعد تشغيل هذا الملف."
  exit 1
fi
if grep -q 'CHANGE_THIS_TO_A_LONG_RANDOM_PASSWORD' .env; then
  echo "غيّر ADMIN_PASSWORD في ملف .env أولاً."
  exit 1
fi
docker compose up -d --build
echo "FLEX SOLVER started. Check: docker compose ps"
