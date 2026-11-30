#!/bin/zsh
# Double-click from Finder, or run from Terminal.
cd "$(dirname "$0")" || exit 1
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv || exit 1
fi
if ! .venv/bin/python -c 'import aiohttp, serial, PIL' >/dev/null 2>&1; then
  .venv/bin/python -m pip install -r requirements.txt || exit 1
fi
printf '知学侠机器人 USB 测试台：http://127.0.0.1:8081\n关闭此窗口或按 Ctrl+C 停止服务。\n'
exec .venv/bin/python usb_test_server.py
