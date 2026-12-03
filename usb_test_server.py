"""Local USB workbench. Run: python usb_test_server.py (no cloud credentials needed)."""
import argparse
import asyncio
import getpass
import json
import logging
import os
import sys
import warnings
from contextlib import closing
from pathlib import Path

import serial
from aiohttp import web

from desktopcat.classroom import ClassroomService, SERVICE
from desktopcat.local_media import binary_field
from desktopcat.usb import Device, screen_pixels, usb_ports

ROOT = Path(__file__).resolve().parent
device = Device()
DETECT_LOCK = web.AppKey('usb_detect_lock', asyncio.Lock)


@web.middleware
async def errors(request, handler):
    # Local browser only; reject cross-origin control of connected hardware.
    origin = request.headers.get('Origin')
    if origin and origin != f'{request.scheme}://{request.host}':
        return web.json_response({'error': '不接受跨站控制请求'}, status=403)
    if request.host not in {'127.0.0.1:8081', 'localhost:8081'}:
        return web.json_response({'error': '请通过本机地址访问'}, status=403)
    try:
        response = await handler(request)
        if request.path in {'/', '/embodied', '/classroom'} or request.path.startswith('/static/'):
            response.headers.setdefault('Cache-Control', 'no-cache')
        return response
    except (RuntimeError, ValueError, TimeoutError, serial.SerialException, ImportError, OSError) as exc:
        return web.json_response({'error': str(exc)}, status=400)


async def ports(request):
    return web.json_response({'ports': [{'device': p.device, 'label': f'{p.description} · {p.device}'}
                                       for p in usb_ports()]})


async def connect(request):
    data = await request.json()
    tab = data.get('tab_id')
    async with device.lock:
        service = request.app[SERVICE]
        if tab and service.debug_tab and service.debug_tab != tab:
            connected, _ = await usb_connection()
            if not connected:
                service.debug_tab = None
        service.check_debug_access(tab)
        status = await asyncio.to_thread(device.connect, str(data.get('port', '')))
        service.debug_tab = tab
    return web.json_response(status)


async def disconnect(request):
    payload = await request.json() if request.can_read_body and request.content_type == 'application/json' else {}
    if not isinstance(payload, dict):
        raise ValueError('断开请求格式无效')
    async with device.lock:
        service = request.app[SERVICE]
        if payload.get('tab_id') and service.debug_tab != payload['tab_id']:
            return web.json_response({'ok': True})
        service.check_debug_access()
        await asyncio.to_thread(device.close)
        service.debug_tab = None
    return web.json_response({'ok': True})


async def recognize_wake(request):
    service = request.app[SERVICE]
    tab = request.headers.get('X-USB-Tab')
    if not tab or tab != service.debug_tab:
        return web.json_response({'error': '请先连接机器人 USB'}, status=409)
    service.check_debug_access(tab)
    embodied = service.embodied
    if embodied.policy_block(active=True):
        return web.json_response({'matched': False})
    body = await request.json()
    if not isinstance(body, dict):
        raise ValueError('请求体必须为 JSON 对象')
    pcm = binary_field(body.get('pcm16_b64'), 256_000)

    confirm = body.get('confirm') is True

    def match():
        if not confirm and service.speech.recognize(pcm, grammar=['你好 知 学 侠', '[unk]']) != '你好知学侠':
            return {'matched': False}
        if not embodied.profile.snapshot()['owner_only_voice']:
            return {'matched': True}
        isolated = embodied.separate_owner_audio(pcm) if confirm else None
        owner = isolated[1] if isolated is not None else embodied.verify_live_audio(pcm, owner_only=True)
        if owner.get('allowed') and owner.get('is_owner'):
            return {'matched': True}
        # A short keyword can match the words before it contains enough
        # phonetic evidence for the ordinary owner threshold.
        if not confirm and not owner.get('recognized') and any(s['is_owner'] for s in embodied.voiceprint.list_speakers()):
            return {'matched': False, 'needs_owner': True}
        return {'matched': False}

    result = await asyncio.to_thread(match)
    if tab != service.debug_tab or service.robot_owner is not None or embodied.policy_block(active=True):
        result = {'matched': False}
    return web.json_response(result, headers={'Cache-Control': 'no-store'})


async def command(request):
    body = await request.json()
    action = body.get('action')
    def number(key, low, high):
        value = int(body.get(key, low))
        if not low <= value <= high:
            raise ValueError(f'{key} 超出允许范围')
        return value
    binary = None
    if action in {'STATUS', 'STOP', 'STOPAUDIO', 'CENTER', 'CAMERA', 'MIC', 'DRAIN'}:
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
    elif action == 'FACE':
        cmd = f"FACE {number('animation', 1, 8)}"
    elif action == 'CALLHUD':
        cmd = f"CALLHUD {number('level', -1, 100)}"
    elif action == 'FOCUSHUD':
        cmd = f"FOCUSHUD {number('seconds', -1, 25 * 60)}"
    elif action == 'SCREEN':
        cmd = 'SCREEN'
        binary = await asyncio.to_thread(screen_pixels, str(body.get('text', '你好，知学侠机器人')),
                                         landscape=body.get('landscape') is True)
    else:
        raise ValueError('未知测试命令')
    service = request.app[SERVICE]
    epoch = request.headers.get('X-USB-Playback-Epoch')
    kind, data = await device.request(cmd, binary, check=lambda: service.check_debug_access(body.get('tab_id')),
                                      playback_epoch=int(epoch) if epoch is not None else body.get('playback_epoch'))
    if (action == 'MIC' and kind != 'PCM') or (action == 'CAMERA' and kind != 'JPEG'):
        raise RuntimeError('设备未返回有效的媒体数据')
    if kind in {'JPEG', 'PCM'}:
        return web.Response(body=data, content_type='image/jpeg' if kind == 'JPEG' else 'application/octet-stream',
                            headers={'Cache-Control': 'no-store'})
    text = data.decode()
    return web.json_response({'confirmed': True, 'result': json.loads(text) if text.startswith('{') else text})


async def play(request):
    pcm = await request.read()
    if not pcm or len(pcm) > 3200 or len(pcm) % 2:
        raise ValueError('音频块长度无效')
    service = request.app[SERVICE]
    epoch = request.headers.get('X-USB-Playback-Epoch')
    voice = ' VOICE' if device.emotion_display and request.headers.get('X-USB-Speech') == '1' else ''
    kind, _ = await device.request(f'PLAY {len(pcm)}{voice}', pcm,
                                   playback_epoch=int(epoch) if epoch is not None else None,
                                   check=lambda: service.check_debug_access(request.headers.get('X-USB-Tab')
                                                                             or request.query.get('tab_id')))
    if kind != 'OK':
        raise RuntimeError('未收到扬声器播放确认')
    return web.json_response({'confirmed': True})


async def detect(request):
    jpeg = await request.read()
    request.app[SERVICE].check_debug_access(request.query.get('tab_id'))
    async with request.app[DETECT_LOCK]:
        points = await asyncio.to_thread(device.detect, jpeg)
    return web.json_response({'points': points})


async def usb_connection():
    serial_port = device.port
    connected = bool(serial_port is not None and getattr(serial_port, 'is_open', False))
    port_name = None
    if connected:
        for attr in ('port', 'name'):
            raw = getattr(serial_port, attr, None)
            if isinstance(raw, str) and raw:
                port_name = raw
                break
        # PySerial can still report is_open after a cable is physically removed.
        if isinstance(serial_port, serial.Serial) and port_name:
            present = (Path(port_name).exists() if os.name == 'posix'
                       else any(p.device == port_name for p in await asyncio.to_thread(usb_ports)))
            if not present:
                connected, port_name = False, None
    return connected, port_name


async def hardware_status(request):
    """Read-only USB link: connected, port name, and whether this tab owns it."""
    tab_id = request.query.get('tab_id') or ''
    connected, port_name = await usb_connection()
    service = request.app[SERVICE]
    owner = service.debug_tab if isinstance(service.debug_tab, str) and service.debug_tab else None
    if owner is None:
        fallback = getattr(service, 'debug_owner_tab_id', None)
        if isinstance(fallback, str) and fallback:
            owner = fallback
    status = {
        'connected': connected,
        'owned_by_tab': bool(connected and tab_id and owner == tab_id),
        'port': port_name,
    }
    if connected and device.buffered_media:
        status['buffered_media'] = True
        status['full_duplex'] = device.full_duplex
    if connected and device.emotion_display:
        status['emotion_display'] = True
    if connected and device.call_display:
        status['call_display'] = True
    if connected and device.focus_display:
        status['focus_display'] = True
    return web.json_response(status)


async def index(request):
    return web.FileResponse(ROOT / 'web/embodied.html', headers={'X-Frame-Options': 'DENY'})


async def color_classroom(request):
    return web.FileResponse(ROOT / 'web/color-classroom.html', headers={'X-Frame-Options': 'DENY'})


async def hardware(request):
    raise web.HTTPFound('/?tab=hardware')


async def print_source(request):
    return web.FileResponse(ROOT / '3Dprint.3mf',
                            headers={'Content-Disposition': 'attachment; filename="3Dprint.3mf"'})


async def startup(app):
    device.loop = asyncio.get_running_loop()
    device.check_background_access = app[SERVICE].check_debug_access


async def cleanup(app):
    async with device.lock:
        await asyncio.to_thread(device.close)

    def close_tracker():
        with device.detect_lock:
            if device.tracker:
                device.tracker.close()
                device.tracker = None
    await asyncio.to_thread(close_tracker)


def create_app(*, settings_file=None, memory_db=None):
    from desktopcat import ai_settings, embodied, mapping_routes, qwen, spectral

    app = web.Application(middlewares=[errors], client_max_size=2_000_000)
    app[SERVICE] = ClassroomService(device)
    app[DETECT_LOCK] = asyncio.Lock()
    app.router.add_get('/', index)
    app.router.add_get('/embodied', index)
    app.router.add_get('/classroom', color_classroom)
    app.router.add_get('/static/classroom.html', index)
    app.router.add_get('/static/embodied.html', index)
    app.router.add_get('/static/index.html', hardware)
    app.router.add_get('/hardware', hardware)
    app.router.add_get('/hardware/3Dprint.3mf', print_source)
    app.router.add_static('/hardware/frames/', ROOT / 'upload_facial_expression/data')
    app.router.add_get('/ws/classroom', app[SERVICE].websocket)
    qwen.register(app)
    ai_settings.register(app, settings_file)
    mapping_routes.register(app)
    spectral.register(app)
    app[SERVICE].embodied = embodied.register(app, device, memory_db=memory_db)
    app.router.add_get('/api/ports', ports)
    app.router.add_get('/api/hardware/status', hardware_status)
    app.router.add_post('/api/connect', connect)
    app.router.add_post('/api/disconnect', disconnect)
    app.router.add_post('/api/voice/wake', recognize_wake)
    app.router.add_post('/api/command', command)
    app.router.add_post('/api/play', play)
    app.router.add_post('/api/detect', detect)
    app.router.add_static('/static/', ROOT / 'web')
    app.on_startup.append(startup)
    app.on_shutdown.append(app[SERVICE].shutdown)
    app.on_cleanup.append(cleanup)
    return app


def configure_parent_pin():
    from desktopcat import ai_settings
    from desktopcat.database import DATABASE_PATH_SETTING, KEY_FILE_SETTING, database_api, resolve_local_database
    from desktopcat.memory_store import LocalMemoryStore
    from desktopcat.parent_controls import PIN_SETTING, ParentControls

    if not sys.stdin.isatty():
        raise SystemExit('请在设备本机的交互式终端设置家长验证码')
    settings = ai_settings.read_values(ai_settings.ENV_PATH, names=(PIN_SETTING, DATABASE_PATH_SETTING, KEY_FILE_SETTING))
    database_error = database_api(None).Error
    try:
        path, db_key = resolve_local_database(settings)
        database_error = database_api(db_key).Error
        with closing(LocalMemoryStore(path, db_key=db_key)) as store, warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            parent = ParentControls(store, settings[PIN_SETTING])
            current = getpass.getpass('当前家长验证码：') if parent.pin_ready else None
            new = getpass.getpass('新家长验证码（6 至 12 位数字）：')
            if new != getpass.getpass('再次输入新家长验证码：'):
                raise ValueError('两次输入的新验证码不一致')
            parent.configure_pin(current, new)
    except (KeyboardInterrupt, EOFError):
        raise SystemExit('已取消家长验证码设置') from None
    except getpass.GetPassWarning:
        raise SystemExit('此终端无法隐藏输入，请使用设备本机的交互式终端') from None
    except (OSError, RuntimeError, ValueError, database_error) as exc:
        raise SystemExit(str(exc)) from None
    print('家长验证码已保存。请在「成长与家长」使用新验证码。')


def main():
    parser = argparse.ArgumentParser(description='知途慧伴本地服务')
    parser.add_argument('--set-parent-pin', action='store_true', help='在本机终端设置或更新家长验证码')
    if parser.parse_args().set_parent_pin:
        configure_parent_pin()
        return
    logging.basicConfig(level=logging.INFO)
    try:
        app = create_app()
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'本地服务启动失败 · {exc}\n')
    web.run_app(app, host='127.0.0.1', port=8081)


if __name__ == '__main__':
    main()
