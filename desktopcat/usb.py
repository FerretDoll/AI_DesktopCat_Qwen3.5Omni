"""USB workbench device, firmware protocol, and screen payloads."""

import asyncio
import io
import json
import struct
import threading
import time
from collections import deque
from pathlib import Path

import serial
from serial.tools import list_ports
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
# Leave room for the command header in the ESP32-S3 HWCDC 256-byte RX buffer.
PLAY_BLOCK_BYTES = 192
REPLY_TIMEOUT = 6
# A MIC/CAMERA frame that loses bytes used to block until this full budget.
# Once the reply has started (or a short command has gone quiet), 1.5s without
# a new byte means the frame is gone: flush and let the caller retry.
STALL_TIMEOUT = 1.5
# USB transactions remain indivisible, but a ready lane gets a turn even if
# another lane is continuously refilled. PLAY gets most of the spare bandwidth.
SERIAL_SLOTS = ('play', 'mic', 'play', 'camera', 'play', 'mic', 'play', 'control')
SERIAL_LIMITS = {'play': 8, 'mic': 4, 'camera': 8, 'control': 16, 'stop': 8}
CAMERA_CACHE_SECONDS = .085
LEGACY_AUDIO_TAIL = .125  # Old PLAY/TONE ACKs can precede the last samples in DMA.


def usb_ports():
    return [p for p in list_ports.comports()
            if p.vid is not None or "usb" in (p.device + " " + p.hwid).lower()]


class Device:
    def __init__(self):
        self.port = None
        self.sequence = 0
        self.lock = asyncio.Lock()
        self.io_lock = threading.RLock()
        self.tracker = None
        self.detect_lock = threading.Lock()
        self.buffered_media = False
        self.full_duplex = False
        self.emotion_display = False
        self.call_display = False
        self.focus_display = False
        self.play_block_bytes = PLAY_BLOCK_BYTES
        self._link_generation = 0
        self._play_generation = 0
        self._playback_epoch = 0
        self._latest_camera = None
        self._legacy_audio_until = 0
        self._queues = {lane: deque() for lane in SERIAL_LIMITS}
        self._inflight = dict.fromkeys(SERIAL_LIMITS, 0)
        self._slot = 0
        self._worker = None
        self.loop = None
        self.check_background_access = None

    def close(self):
        with self.io_lock:
            if self.port:
                self.port.close()
            self.port = None
            self.buffered_media = False
            self.full_duplex = False
            self.emotion_display = False
            self.call_display = False
            self.focus_display = False
            self.play_block_bytes = PLAY_BLOCK_BYTES
            self._link_generation += 1
            self._playback_epoch = 0
            self._latest_camera = None
            self._legacy_audio_until = 0

    async def request(self, command, binary=None, *, check=None, playback_epoch=None):
        """All live USB consumers go here. WAIT never holds the serial lane."""
        action = command.split(maxsplit=1)[0]
        lane = {'PLAY': 'play', 'TONE': 'play', 'DRAIN': 'play',
                'MIC': 'mic', 'CAMERA': 'camera', 'STOPAUDIO': 'stop'}.get(action, 'control')
        if lane in {'stop', 'play'} and (lane == 'stop' or playback_epoch is not None):
            if check is not None:
                check()
            if playback_epoch is not None:
                if type(playback_epoch) is not int or not 0 <= playback_epoch < 2**53:
                    raise ValueError('USB 播放序号无效')
                if playback_epoch < self._playback_epoch:
                    if lane == 'stop':
                        return 'OK', b'stopped'
                    raise RuntimeError('USB 播放已停止')
        if self._inflight[lane] >= SERIAL_LIMITS[lane]:
            raise RuntimeError('USB 请求队列已满，请稍后重试')
        if lane == 'stop':
            if playback_epoch is not None:
                self._playback_epoch = playback_epoch
            self._play_generation += 1
            # The dispatcher cannot cut across a framed wire transaction. Do
            # discard everything behind it, including sleeping WAIT retries.
            while self._queues['play']:
                *_, pending = self._queues['play'].popleft()
                if not pending.done():
                    pending.set_exception(RuntimeError('USB 播放已停止'))
        self._inflight[lane] += 1
        loop = asyncio.get_running_loop()
        generation = self._link_generation
        play_generation = self._play_generation
        # Retry an entire wire packet, never an earlier accepted fragment.
        block = self.play_block_bytes
        commands = [(command, binary)]
        if action == 'PLAY' and binary and self.buffered_media and len(binary) > block:
            suffix = ' VOICE' if command.endswith(' VOICE') else ''
            commands = [(f'PLAY {len(chunk)}{suffix}', chunk) for offset in range(0, len(binary), block)
                        if (chunk := binary[offset:offset + block])]
        try:
            for command, binary in commands:
                deadline = loop.time() + 3
                while True:
                    if lane == 'play' and play_generation != self._play_generation:
                        raise RuntimeError('USB 播放已停止')
                    result = loop.create_future()
                    job = (generation, check, command, binary, result)
                    self._queues[lane].append(job)
                    if not self._worker or self._worker.done():
                        self._worker = loop.create_task(self._dispatch())
                    try:
                        reply = await result
                    except asyncio.CancelledError:
                        if job in self._queues[lane]:
                            self._queues[lane].remove(job)
                        raise
                    if lane == 'play' and play_generation != self._play_generation:
                        raise RuntimeError('USB 播放已停止')
                    if reply != ('OK', b'WAIT') or action not in {'PLAY', 'TONE', 'DRAIN', 'MIC'}:
                        break
                    if loop.time() >= deadline:
                        raise TimeoutError('USB 音频缓冲等待超时')
                    await asyncio.sleep(.018 if action == 'MIC' else .025)
            return reply
        finally:
            self._inflight[lane] -= 1

    async def _dispatch(self):
        while True:
            lane = 'stop'
            if not self._queues['stop'] and self.full_duplex and self._queues['mic']:
                # A buffered MIC poll is short, even when there is no PCM yet.
                # WAIT retries sleep outside the dispatcher so video and TX can run.
                lane = 'mic'
            elif not self._queues['stop']:
                for _ in SERIAL_SLOTS:
                    lane = SERIAL_SLOTS[self._slot]
                    self._slot = (self._slot + 1) % len(SERIAL_SLOTS)
                    if self._queues[lane]:
                        break
                else:
                    return
            generation, check, command, binary, result = self._queues[lane].popleft()
            try:
                async with self.lock:  # Connect/disconnect also take this lifecycle lock.
                    if result.cancelled():
                        continue
                    if check is not None:
                        check()
                    if generation != self._link_generation:
                        raise RuntimeError('USB 设备已断开或重新连接')
                    cached = self._latest_camera if command == 'CAMERA' else None
                    if cached and time.monotonic() - cached[0] < CAMERA_CACHE_SECONDS:
                        reply = ('JPEG', cached[1])
                    elif not self.buffered_media and command in {'DRAIN', 'MIC'} and time.monotonic() < self._legacy_audio_until:
                        reply = ('OK', b'WAIT')
                    elif command == 'DRAIN' and not self.buffered_media and self.port and self.port.is_open:
                        reply = ('OK', b'drained')
                    else:
                        wire = 'MIC POLL' if command == 'MIC' and self.buffered_media else command
                        reply = await asyncio.to_thread(self.exchange, wire, binary)
                        if not self.buffered_media and command.startswith(('PLAY ', 'TONE ')) and reply[0] == 'OK':
                            self._legacy_audio_until = time.monotonic() + LEGACY_AUDIO_TAIL
                        if command == 'STOPAUDIO' and reply[0] == 'OK':
                            self._legacy_audio_until = 0
                        if command == 'CAMERA' and reply[0] == 'JPEG':
                            self._latest_camera = (time.monotonic(), reply[1])
                if not result.done():
                    result.set_result(reply)
            except Exception as exc:
                if not result.done():
                    result.set_exception(exc)

    def queue_servo(self, ch, angle):
        """Synchronous MCP callbacks may run on the web loop or a worker thread."""
        loop = self.loop
        if not self.port or not self.port.is_open or not loop or loop.is_closed():
            return False
        generation = self._link_generation

        def check():
            if generation != self._link_generation:
                raise RuntimeError('USB 设备已断开或重新连接')
            if self.check_background_access is not None:
                self.check_background_access()

        async def send():
            try:
                await self.request(f'SERVO {ch} {angle}', check=check)
            except Exception:
                pass  # The digital twin remains usable without a hardware ACK.

        def enqueue():
            if generation == self._link_generation:
                loop.create_task(send())
        try:
            loop.call_soon_threadsafe(enqueue)
        except RuntimeError:  # The server can close its loop between the check and enqueue.
            return False
        return True

    def _reset_input(self):
        if self.port and self.port.is_open:
            try:
                self.port.reset_input_buffer()
            except OSError:
                pass  # A disconnected port must not hide the original failure.

    def _read_within(self, budget, read):
        # Cap the port's own timeout so a stalled read cannot sit for a full
        # second after the stall budget is already almost gone. Ports without a
        # numeric timeout (tests) return buffered bytes immediately.
        port = self.port
        timeout = getattr(port, 'timeout', None)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            return read()
        port.timeout = min(timeout, max(0.0, budget))
        try:
            return read()
        finally:
            port.timeout = timeout

    def _stalled(self, progress, now):
        return progress is not None and now - progress >= STALL_TIMEOUT

    def read_exact(self, size, deadline=None, progress=None):
        data = bytearray()
        if deadline is None:
            deadline = time.monotonic() + REPLY_TIMEOUT
        while len(data) < size:
            if not self.port or not self.port.is_open:
                raise RuntimeError('USB 设备已断开')
            now = time.monotonic()
            if now >= deadline or self._stalled(progress, now):
                break
            budget = deadline - now
            if progress is not None:
                budget = min(budget, STALL_TIMEOUT - (now - progress))
            chunk = self._read_within(budget, lambda: self.port.read(size - len(data)))
            if chunk:
                data.extend(chunk)
                progress = now
        if len(data) != size:
            self._reset_input()
            raise TimeoutError('USB 回传超时，请检查固件或重新连接')
        return bytes(data), progress

    def response(self, seq, deadline=None, *, stall_from_start=False):
        now = time.monotonic()
        if deadline is None:
            deadline = now + REPLY_TIMEOUT
        # Short commands arm the stall immediately. SCREEN stays on the full
        # deadline until the first byte, then the same stall applies mid-frame.
        progress = now if stall_from_start else None
        line = b''
        try:
            while True:
                if not self.port or not self.port.is_open:
                    raise RuntimeError('USB 设备已断开')
                now = time.monotonic()
                if now >= deadline or self._stalled(progress, now):
                    break
                budget = deadline - now
                if progress is not None:
                    budget = min(budget, STALL_TIMEOUT - (now - progress))
                piece = self._read_within(budget, lambda: self.port.readline(512 - len(line)))
                if piece:
                    line += piece
                    progress = now
                if not line.endswith(b'\n') and len(line) < 512:
                    continue  # readline can return a partial header after one read timeout.
                header, line = line, b''
                if not header.startswith(b'@USB '):
                    continue  # Boot/driver diagnostics are not protocol packets.
                if not header.endswith(b'\n'):
                    raise ValueError('USB 数据头损坏，请重新连接')
                try:
                    _, request_id, kind, size = header.decode('ascii').split()
                    request_id, size = int(request_id), int(size)
                except ValueError as exc:
                    raise ValueError('USB 数据头损坏，请重新连接') from exc
                if kind not in {'OK', 'ERR', 'JPEG', 'PCM'}:
                    raise ValueError('USB 数据头损坏，请重新连接')
                if not 0 <= size <= 2_000_000:
                    raise ValueError('USB 数据长度无效')
                payload, progress = self.read_exact(size, deadline, progress)
                newline, progress = self.read_exact(1, deadline, progress)
                if newline != b'\n':
                    raise ValueError('USB 数据边界损坏')
                if request_id != seq:
                    continue
                if kind == 'ERR':
                    raise RuntimeError(payload.decode('utf-8', errors='replace'))
                return kind, payload
        except ValueError:
            self._reset_input()
            raise
        self._reset_input()
        raise TimeoutError('设备没有回复 USB 测试协议，请烧录 integrated 固件并启用 USB_TEST_MODE')

    def exchange(self, command, binary=None):
        with self.io_lock:
            block = self.play_block_bytes
            if binary and command == f'PLAY {len(binary)}' and len(binary) > block:
                for offset in range(0, len(binary), block):
                    chunk = binary[offset:offset + block]
                    kind, payload = self._exchange(f'PLAY {len(chunk)}', chunk)
                    if kind != 'OK':
                        raise RuntimeError('未收到扬声器播放确认')
                return kind, payload
            return self._exchange(command, binary)

    def _exchange(self, command, binary):
        with self.io_lock:
            if not self.port or not self.port.is_open:
                raise RuntimeError('请先连接 USB 设备')
            self.sequence += 1
            seq = self.sequence
            try:
                # SCREEN may sit quietly while the panel copies a full frame.
                # MIC/CAMERA and the other short commands should give up after a stall.
                slow = command == 'SCREEN'
                chunked_screen = slow and binary is not None and self.play_block_bytes == 3200
                wire = 'SCREEN STREAM' if chunked_screen else command
                self._write_all(f'{seq} {wire}\n'.encode())
                if slow:
                    kind, ready = self.response(seq)
                    if ready != b'READY':
                        raise RuntimeError('屏幕未准备好')
                if chunked_screen:
                    for offset in range(0, len(binary), 3200):
                        self._write_all(binary[offset:offset + 3200])
                        if offset + 3200 < len(binary) and self.response(seq, stall_from_start=True) != ('OK', b'NEXT'):
                            raise RuntimeError('屏幕未确认像素块')
                elif binary is not None:
                    self._write_all(binary)
                return self.response(seq, stall_from_start=not slow)
            except serial.SerialException:
                # Serial errors (including a write timeout) bypass the response reader.
                self._reset_input()
                raise

    def _write_all(self, data):
        data = memoryview(data)
        while data:
            sent = self.port.write(data)
            if not sent:
                raise serial.SerialTimeoutException('USB 写入超时')
            data = data[sent:]

    def connect(self, name):
        with self.io_lock:
            self.close()
            if name not in {p.device for p in usb_ports()}:
                raise ValueError('串口不存在，请刷新列表')
            try:
                self.port = serial.Serial(name, 115200, timeout=1, write_timeout=5, exclusive=True)
                time.sleep(2)
                self.port.reset_input_buffer()
                _, payload = self.exchange('STATUS')
                status = json.loads(payload)
                if status.get('firmware') != 'usb-test-1':
                    raise RuntimeError('固件协议版本不匹配')
                self.buffered_media = status.get('buffered_media') is True
                self.full_duplex = status.get('full_duplex') is True
                self.emotion_display = status.get('emotion_display') is True
                self.call_display = status.get('call_display') is True
                self.focus_display = status.get('focus_display') is True
                if self.buffered_media and status.get('play_block_bytes') == 3200:
                    self.play_block_bytes = 3200
                return status
            except Exception:
                self.close()
                raise

    def detect(self, jpeg=None, *, bgr=None):
        # Same MediaPipe Tasks model as the integrated service, with no server import side effects.
        import mediapipe as mp
        import numpy as np
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision
        rgb = (np.array(Image.open(io.BytesIO(jpeg)).convert('RGB')) if bgr is None
               else np.ascontiguousarray(bgr[:, :, ::-1]))
        with self.detect_lock:
            if self.tracker is None:
                path = ROOT / 'upload_facial_expression/integrated/server/models/hand_landmarker.task'
                self.tracker = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
                    base_options=python.BaseOptions(model_asset_path=str(path)), num_hands=1,
                    min_hand_detection_confidence=0.55, min_hand_presence_confidence=0.5))
            result = self.tracker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
        return [[p.x, p.y] for p in result.hand_landmarks[0]] if result.hand_landmarks else []


def screen_pixels(text, *, landscape=False):
    from .reports import FONT_PATH

    candidates = ['/System/Library/Fonts/PingFang.ttc', '/System/Library/Fonts/STHeiti Medium.ttc', 'C:/Windows/Fonts/msyh.ttc',
                  '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', str(FONT_PATH)]
    font_path = next((p for p in candidates if Path(p).exists()), None)
    if not font_path:
        raise RuntimeError('缺少中文字体，请安装 Noto Sans CJK')
    image = Image.new('RGB', (284, 240) if landscape else (240, 284), '#102c2b')
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(font_path, 24)
    draw.text((16, 20), 'USB · 屏幕测试', font=font, fill='#b6f18b')
    line_width = 10 if landscape else 8
    lines = [text[i:i + line_width] for i in range(0, min(len(text), 48), line_width)]
    for index, line in enumerate(lines):
        draw.text((16, 68 + index * 30), line, font=font, fill='white')
    if landscape:
        image = image.transpose(Image.Transpose.ROTATE_90)
    return b''.join(struct.pack('<H', ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))
                    for r, g, b in zip(*[iter(image.tobytes())] * 3))
