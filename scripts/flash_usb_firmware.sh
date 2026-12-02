#!/bin/zsh
# Flash the prebuilt USB-mode integrated firmware to XIAO ESP32S3 without erasing LittleFS (0x290000).
# Usage:
#   ./scripts/flash_usb_firmware.sh [--dry-run] [/dev/cu.usbmodemXXXX]
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD_DIR="$ROOT/build/usb"
DRY_RUN=0
PORT=""

for arg in "$@"; do
  if [[ "$arg" == "--dry-run" ]]; then
    DRY_RUN=1
  elif [[ -z "$PORT" ]]; then
    PORT="$arg"
  else
    print -u2 "用法: $0 [--dry-run] [/dev/cu.usbmodemXXXX]"
    exit 2
  fi
done

ESPTOOL="$(ls -1 "$HOME"/Library/Arduino15/packages/esp32/tools/esptool_py/*/esptool 2>/dev/null | sort -V | tail -n 1 || true)"
if [[ -z "$ESPTOOL" || ! -x "$ESPTOOL" ]]; then
  ESPTOOL="$(command -v esptool || command -v esptool.py || true)"
fi
if [[ -z "$ESPTOOL" ]]; then
  print -u2 "错误: 未找到 esptool，请先在 Arduino IDE 中安装 esp32 开发板支持包或安装 esptool。"
  exit 1
fi

BOOT_APP0="$(ls -1 "$HOME"/Library/Arduino15/packages/esp32/hardware/esp32/*/tools/partitions/boot_app0.bin 2>/dev/null | sort -V | tail -n 1 || true)"
BOOTLOADER="$BUILD_DIR/integrated.ino.bootloader.bin"
PARTITIONS="$BUILD_DIR/integrated.ino.partitions.bin"
APP_BIN="$BUILD_DIR/integrated.ino.bin"

for f in "$BOOTLOADER" "$PARTITIONS" "$APP_BIN"; do
  if [[ ! -f "$f" ]]; then
    print -u2 "错误: 缺少固件文件 $f"
    exit 1
  fi
done

if [[ -z "$PORT" ]]; then
  typeset -a candidates
  candidates=(/dev/cu.usbmodem*(N) /dev/cu.usbserial*(N) /dev/cu.wchusbserial*(N) /dev/cu.SLAB_USBtoUART*(N))
  if (( ${#candidates[@]} == 0 )); then
    if (( DRY_RUN )); then
      PORT="/dev/cu.usbmodem<自动检测>"
    else
      print -u2 "未检测到 ESP32 USB 串口。请插入支持数据传输的 USB-C 线后重试，或手动指定串口路径。"
      print -u2 "当前串口列表:"
      ls -1 /dev/cu.* 2>/dev/null >&2 || true
      exit 1
    fi
  elif (( ${#candidates[@]} == 1 )); then
    PORT="${candidates[1]}"
  else
    print -u2 "检测到多个 USB 串口，请手动指定要烧录的串口:"
    printf '  %s\n' "${candidates[@]}" >&2
    exit 1
  fi
fi

typeset -a CMD
CMD=(
  "$ESPTOOL"
  --chip esp32s3
  --port "$PORT"
  --baud 921600
  --before default-reset
  --after hard-reset
  write-flash -z
  --flash-mode keep
  --flash-freq keep
  --flash-size keep
  0x0 "$BOOTLOADER"
  0x8000 "$PARTITIONS"
)
if [[ -n "$BOOT_APP0" && -f "$BOOT_APP0" ]]; then
  CMD+=(0xe000 "$BOOT_APP0")
fi
CMD+=(0x10000 "$APP_BIN")

print "目标芯片: XIAO ESP32S3 (USB_TEST_MODE=1, 保留 0x290000 LittleFS 表情分区)"
print "烧录串口: $PORT"
print "使用工具: $ESPTOOL"

if (( DRY_RUN )); then
  print "[dry-run] 即将执行的命令:"
  printf '  %q' "${CMD[@]}"
  print ""
  exit 0
fi

"${CMD[@]}"
print ""
print "烧录完成！屏幕应显示 USB TEST READY。"
print "下一步: 保持串口监视器关闭，运行 ./start_usb_test.command 后打开 http://127.0.0.1:8081/hardware 连接设备。"
