#!/bin/zsh
# Double-click from Finder, or run from Terminal.
cd "$(dirname "$0")" || exit 1
runtime=.venv-classroom/bin/python
if [[ ! -x "$runtime" ]]; then
  if [[ -x .venv/bin/python ]]; then
    runtime=.venv/bin/python
  else
    python3 -m venv .venv-classroom || exit 1
  fi
fi
if ! "$runtime" -c 'import aiohttp, serial, PIL, dotenv' >/dev/null 2>&1; then
  "$runtime" -m pip install -r requirements.txt || exit 1
fi
printf '课堂视频对话：http://127.0.0.1:8081/?activity=video\n互动课堂：http://127.0.0.1:8081/\n硬件调试：http://127.0.0.1:8081/hardware\n按 Ctrl+C 停止服务。\n'
exec "$runtime" usb_test_server.py
