"""Local USB workbench. Run: python usb_test_server.py (no cloud credentials needed)."""
import asyncio
import io
import json
import logging
import struct
import time
from pathlib import Path

import serial
from serial.tools import list_ports
from aiohttp import web
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent


def usb_ports():
    return [p for p in list_ports.comports()
            if p.vid is not None or "usb" in (p.device + " " + p.hwid).lower()]


class Device:
    def __init__(self):
        self.port = None
        self.sequence = 0
        self.lock = asyncio.Lock()
        self.tracker = None

    def close(self):
        if self.port:
            self.port.close()
        self.port = None

    def read_exact(self, size):
        data = bytearray()
        deadline = time.monotonic() + 6
        while len(data) < size and time.monotonic() < deadline:
            chunk = self.port.read(size - len(data))
            if not chunk:
                raise TimeoutError('USB 回传超时，请检查固件或重新连接')
            data.extend(chunk)
        if len(data) != size:
            raise TimeoutError('USB 数据不完整')
        return bytes(data)

    def response(self, seq):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            line = self.port.readline(512)
            if not line.startswith(b'@USB '):
                continue  # Boot/driver diagnostics are not protocol packets.
            parts = line.decode('ascii').strip().split()
            if len(parts) != 4:
                raise ValueError('USB 数据头损坏，请重新连接')
            _, request_id, kind, size = parts
            size = int(size)
            if not 0 <= size <= 2_000_000:
                raise ValueError('USB 数据长度无效')
            payload = self.read_exact(size)
            if self.read_exact(1) != b'\n':
                raise ValueError('USB 数据边界损坏')
            if int(request_id) != seq:
                continue
            if kind == 'ERR':
                raise RuntimeError(payload.decode('utf-8', errors='replace'))
            return kind, payload
        raise TimeoutError('设备没有回复 USB 测试协议，请烧录 integrated 固件并启用 USB_TEST_MODE')

    def exchange(self, command, binary=None):
        if not self.port or not self.port.is_open:
            raise RuntimeError('请先连接 USB 设备')
        self.sequence += 1
        seq = self.sequence
        self.port.write(f'{seq} {command}\n'.encode())
        if command == 'SCREEN':
            kind, ready = self.response(seq)
            if ready != b'READY':
                raise RuntimeError('屏幕未准备好')
        if binary is not None:
            self.port.write(binary)
        return self.response(seq)

    def connect(self, name):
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
            return status
        except Exception:
            self.close()
            raise

    def detect(self, jpeg):
        # Same MediaPipe Tasks model as the integrated service, with no server import side effects.
        import mediapipe as mp
        import numpy as np
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision
        if self.tracker is None:
            path = ROOT / 'upload_facial_expression/integrated/server/models/hand_landmarker.task'
            self.tracker = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
                base_options=python.BaseOptions(model_asset_path=str(path)), num_hands=1,
                min_hand_detection_confidence=0.55, min_hand_presence_confidence=0.5))
        rgb = np.array(Image.open(io.BytesIO(jpeg)).convert('RGB'))
        result = self.tracker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
        return [[p.x, p.y] for p in result.hand_landmarks[0]] if result.hand_landmarks else []


device = Device()


def screen_pixels(text):
    candidates = ['/System/Library/Fonts/PingFang.ttc', '/System/Library/Fonts/STHeiti Medium.ttc', 'C:/Windows/Fonts/msyh.ttc',
                  '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc']
    font_path = next((p for p in candidates if Path(p).exists()), None)
    if not font_path:
        raise RuntimeError('缺少中文字体，请安装 Noto Sans CJK')
    image = Image.new('RGB', (240, 284), '#102c2b')
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(font_path, 24)
    draw.text((16, 20), 'USB · 屏幕测试', font=font, fill='#b6f18b')
    lines = [text[i:i + 8] for i in range(0, min(len(text), 48), 8)]
    for index, line in enumerate(lines):
        draw.text((16, 68 + index * 30), line, font=font, fill='white')
    return b''.join(struct.pack('<H', ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3))
                    for r, g, b in zip(*[iter(image.tobytes())] * 3))


@web.middleware
async def errors(request, handler):
    # Local browser only; reject cross-origin control of connected hardware.
    origin = request.headers.get('Origin')
    if origin and origin != f'{request.scheme}://{request.host}':
        return web.json_response({'error': '不接受跨站控制请求'}, status=403)
    if request.host not in {'127.0.0.1:8081', 'localhost:8081'}:
        return web.json_response({'error': '请通过本机地址访问'}, status=403)
    try:
        return await handler(request)
    except (RuntimeError, ValueError, TimeoutError, serial.SerialException, ImportError, OSError) as exc:
        return web.json_response({'error': str(exc)}, status=400)


async def ports(request):
    return web.json_response({'ports': [{'device': p.device, 'label': f'{p.description} · {p.device}'}
                                       for p in usb_ports()]})


async def connect(request):
    data = await request.json()
    async with device.lock:
        status = await asyncio.to_thread(device.connect, str(data.get('port', '')))
    return web.json_response(status)


async def disconnect(request):
    async with device.lock:
        device.close()
    return web.json_response({'ok': True})


async def command(request):
    body = await request.json()
    action = body.get('action')
    def number(key, low, high):
        value = int(body.get(key, low))
        if not low <= value <= high:
            raise ValueError(f'{key} 超出允许范围')
        return value
    binary = None
    if action in {'STATUS', 'STOP', 'CENTER', 'CAMERA', 'MIC'}:
        cmd = action
    elif action == 'SERVO':
        ch = number('channel', 0, 3)
        angle = number('angle', 70 if ch == 3 else 50, 96 if ch == 3 else 130)
        cmd = f'SERVO {ch} {angle}'
    elif action == 'TONE':
        cmd = f"TONE {number('frequency', 100, 2000)} {number('volume', 1, 50)}"
    elif action == 'COLOR':
        cmd = f"COLOR {number('color', 0, 4)}"
    elif action == 'ANIM':
        cmd = f"ANIM {number('animation', 1, 100)}"
    elif action == 'SCREEN':
        cmd = 'SCREEN'
        binary = await asyncio.to_thread(screen_pixels, str(body.get('text', '你好，知学侠机器人')))
    else:
        raise ValueError('未知测试命令')
    async with device.lock:
        kind, data = await asyncio.to_thread(device.exchange, cmd, binary)
    if kind in {'JPEG', 'PCM'}:
        return web.Response(body=data, content_type='image/jpeg' if kind == 'JPEG' else 'application/octet-stream')
    text = data.decode()
    return web.json_response({'confirmed': True, 'result': json.loads(text) if text.startswith('{') else text})


async def play(request):
    pcm = await request.read()
    if not pcm or len(pcm) > 3200 or len(pcm) % 2:
        raise ValueError('音频块长度无效')
    async with device.lock:
        await asyncio.to_thread(device.exchange, f'PLAY {len(pcm)}', pcm)
    return web.json_response({'confirmed': True})


async def detect(request):
    jpeg = await request.read()
    async with device.lock:
        points = await asyncio.to_thread(device.detect, jpeg)
    return web.json_response({'points': points})


async def index(request):
    return web.FileResponse(ROOT / 'web/index.html')


async def cleanup(app):
    async with device.lock:
        device.close()
        if device.tracker:
            device.tracker.close()


def create_app():
    app = web.Application(middlewares=[errors], client_max_size=2_000_000)
    app.router.add_get('/', index)
    app.router.add_get('/api/ports', ports)
    app.router.add_post('/api/connect', connect)
    app.router.add_post('/api/disconnect', disconnect)
    app.router.add_post('/api/command', command)
    app.router.add_post('/api/play', play)
    app.router.add_post('/api/detect', detect)
    app.router.add_static('/static/', ROOT / 'web')
    app.on_cleanup.append(cleanup)
    return app


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    web.run_app(create_app(), host='127.0.0.1', port=8081)
