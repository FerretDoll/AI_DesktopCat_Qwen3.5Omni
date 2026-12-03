#!/bin/zsh
# Double-click from Finder, or run from Terminal.
cd "$(dirname "$0")" || exit 1
runtime=.venv-classroom/bin/python
if [[ ! -x "$runtime" ]]; then
  if [[ -x .venv/bin/python ]]; then
    runtime=.venv/bin/python
  elif command -v python3.12 >/dev/null 2>&1; then
    python3.12 -m venv .venv-classroom || exit 1
  else
    python3 -m venv .venv-classroom || exit 1
  fi
fi
check_runtime() {
  "$runtime" -c 'import cv2, reportlab, usb_test_server; from desktopcat import embodied; from sqlcipher3 import dbapi2; assert hasattr(cv2, "face") and hasattr(cv2, "aruco"), "需要 OpenCV contrib"'
}
if ! check_runtime >/dev/null 2>&1; then
  "$runtime" -m pip install -r requirements.txt || exit 1
  check_runtime || exit 1
fi
if (( $# == 0 )); then
  printf '互动对话：http://127.0.0.1:8081/\n观察物品：http://127.0.0.1:8081/classroom\n硬件调试：http://127.0.0.1:8081/hardware\n按 Ctrl+C 停止服务。\n'
fi
exec "$runtime" usb_test_server.py "$@"
