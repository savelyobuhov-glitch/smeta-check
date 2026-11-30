#!/bin/bash
set -e
cd -- "$(dirname -- "$0")"
runtime="${SMETA_RUNTIME:-$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies}"
python="${SMETA_PYTHON:-$runtime/python/bin/python3}"
if [[ ! -x "$python" && -x .venv/bin/python ]]; then python=.venv/bin/python; fi
if [[ ! -x "$python" ]]; then
  printf '%s\n' 'Нужен Python с зависимостями сервиса. См. README.md.'
  read -r -p 'Enter — закрыть '
  exit 1
fi
port="${SMETA_PORT:-8765}"
if curl -fsS "http://127.0.0.1:$port/api/checks" >/dev/null 2>&1; then
  open "http://127.0.0.1:$port/"
  exit 0
fi
"$python" server.py --port "$port" &
worker=$!
trap 'kill "$worker" 2>/dev/null || true' EXIT
for count in {1..30}; do
  if curl -fsS "http://127.0.0.1:$port/api/checks" >/dev/null 2>&1; then
    open "http://127.0.0.1:$port/"
    wait "$worker"
    exit $?
  fi
  kill -0 "$worker" 2>/dev/null || break
  sleep .25
done
printf '%s\n' 'Сервис не запустился. Смотри сообщение выше.'
read -r -p 'Enter — закрыть '
exit 1
