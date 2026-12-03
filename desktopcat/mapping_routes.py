"""Local camera map sessions and printable calibration material."""

import asyncio
import io
import secrets
import time
from base64 import b64encode
from dataclasses import dataclass, field
from functools import lru_cache

import cv2
import numpy as np
from aiohttp import web
from PIL import Image, UnidentifiedImageError

from .aruco_persona import DICTIONARY_ID
from .depth_map import grid_snapshot, observe_depth, route
from .mapping import BOARD, LANDMARKS, PlaneMap
from .visual_map import VisualMap


PREFIX = '/api/desktop-map'
NO_STORE = {'Cache-Control': 'no-store'}
SESSION_LIMIT = 8
IDLE_SECONDS = 45 * 60


@dataclass
class Session:
    mapping: PlaneMap = field(default_factory=PlaneMap)
    visual: VisualMap | None = None
    obstacles: np.ndarray | None = None
    activity: float = field(default_factory=time.monotonic)
    work: asyncio.Task | None = None

    @property
    def busy(self):
        return self.work is not None and not self.work.done()


def _picture(raw):
    if not 32 <= len(raw) <= 512 * 1024:
        raise ValueError('图像为空或超过 512 KB')
    try:
        with Image.open(io.BytesIO(raw)) as preview:
            if preview.format != 'JPEG' or not all(240 <= value <= 1920 for value in preview.size):
                raise ValueError('请选择 240 至 1920 像素宽高的 JPEG 画面')
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError('图像无法读取') from exc
    image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None:
        raise ValueError('图像无法解码')
    return image


def _observe(session, raw, source, mode, discontinuity):
    image = _picture(raw)
    mapping = session.mapping
    if mode in ('visual', 'visual_scale'):
        calibration = mapping.calibration
        if not calibration:
            return mapping.snapshot('need_calibration')
        if source != calibration.source or image.shape[:2][::-1] != calibration.size:
            if session.visual:
                session.visual.pose = None
                session.visual.camera_pose = None
                session.visual.gap = True
            return {**mapping.snapshot('different_camera'), 'pose': None}
        if session.visual is None:
            session.visual = VisualMap()
        visual = session.visual.track(image, calibration, discontinuity=discontinuity)
        if mode == 'visual_scale' and visual['pose'] is not None:
            visual = session.visual.sample_scale(mapping.scale_marker(image), calibration)
        return {**mapping.snapshot(visual['status']), 'pose': None, 'visual': visual}
    return mapping.sample(image, source) if mode == 'sample' else mapping.track(image, source, discontinuity=discontinuity)


def _add_depth(session, images, units_per_m):
    observed = observe_depth(session.mapping, _picture(images['color']), images['depth'], units_per_m)
    if not observed.any():
        raise ValueError('当前取景在障碍地图范围内没有可用深度')
    session.obstacles = observed if session.obstacles is None else np.maximum(session.obstacles, observed)
    return grid_snapshot(session.obstacles)


def _png(image):
    _, raw = cv2.imencode('.png', image)
    return 'data:image/png;base64,' + b64encode(raw).decode('ascii')


@lru_cache(maxsize=2)
def print_sheet(kind):
    if kind == 'calibrate':
        w, h = (size + 1 for size in BOARD)
        squares = (255 * (np.indices((h, w)).sum(axis=0) % 2)).astype(np.uint8)
        chessboard = np.repeat(np.repeat(squares, 64, axis=0), 64, axis=1)
        title = '摄像头标定棋盘'
        content = '<p>打印选 100% 或实际大小。每格 20 毫米，剪裁时在棋盘四周保留白边。</p>' \
                  f'<img class="board" src="{_png(chessboard)}" alt="9 列、7 行的摄像头标定棋盘">'
    elif kind == 'landmarks':
        title = '桌面定位地标'
        dictionary = cv2.aruco.getPredefinedDictionary(DICTIONARY_ID)
        content = '<p>打印选 100% 或实际大小。黑边外侧长度为 60 毫米。将 30 号和其他地标平贴在同一平面。</p><section>'
        for marker in LANDMARKS:
            image = cv2.aruco.generateImageMarker(dictionary, marker, 192)
            caption = f'{marker} 号' + (' · 原点' if marker == LANDMARKS[0] else '')
            content += f'<figure><img src="{_png(image)}" alt="{caption}"><figcaption>{caption}</figcaption></figure>'
        content += '</section>'
    else:
        raise ValueError('请选择标定棋盘或定位地标')
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{title}</title>
      <style>body{{font:16px/1.45 system-ui,sans-serif;max-width:190mm;margin:12mm auto}}
      h1{{font-size:24px}}img{{display:block;image-rendering:pixelated}}
      .board{{width:180mm;height:140mm;margin:10mm auto}}
      section{{display:grid;grid-template-columns:1fr 1fr;gap:4mm}}
      figure{{break-inside:avoid;margin:0;padding:5mm;text-align:center}}
      figure img{{width:60mm;height:60mm;margin:auto}}figcaption{{padding-top:3mm}}
      @media print{{body{{margin:0 auto}}}}</style><h1>{title}</h1>{content}</html>'''


def register(app):
    sessions = {}

    def trim():
        cutoff = time.monotonic() - IDLE_SECONDS
        for key in [key for key, session in sessions.items() if not session.busy and session.activity < cutoff]:
            del sessions[key]

    def session_for(request):
        trim()
        session = sessions.get(request.headers.get('X-Desktopcat-Map'))
        if not session:
            raise web.HTTPNotFound(text='定位会话已过期，请重新开始')
        if session.busy:
            raise web.HTTPTooManyRequests(text='上一帧仍在处理')
        session.activity = time.monotonic()
        return session

    async def run(session, function, *args):
        if sum(item.busy for item in sessions.values()) >= 2 or session.busy:
            raise web.HTTPTooManyRequests(text='正在处理画面，请稍候')
        session.work = asyncio.create_task(asyncio.to_thread(function, *args))
        session.work.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
        return await asyncio.shield(session.work)

    async def new_session(_request):
        trim()
        if len(sessions) >= SESSION_LIMIT:
            candidates = [key for key, session in sessions.items() if not session.busy]
            if not candidates:
                raise web.HTTPTooManyRequests(text='定位资源已满')
            del sessions[min(candidates, key=lambda key: sessions[key].activity)]
        key = secrets.token_urlsafe(18)
        sessions[key] = session = Session()
        return web.json_response({'session': key, **session.mapping.snapshot('need_calibration')}, headers=NO_STORE)

    async def frame(request):
        raw = await request.read()
        source, mode = request.query.get('source'), request.query.get('mode')
        if source not in ('laptop', 'robot') or mode not in ('sample', 'track', 'visual', 'visual_scale'):
            raise ValueError('请选择有效的相机和定位模式')
        session = session_for(request)
        restart = request.query.get('restart') == '1'
        return web.json_response(await run(session, _observe, session, raw, source, mode, restart), headers=NO_STORE)

    async def depth(request):
        session = session_for(request)
        calibration = session.mapping.calibration
        try:
            units_per_m = int(request.query.get('units_per_m', ''))
        except ValueError:
            raise ValueError('请输入一米对应的深度数值') from None
        if request.content_type != 'multipart/form-data':
            raise ValueError('请上传同一时刻的彩色 JPEG 和深度 PNG')
        limits = {'color': 512 * 1024, 'depth': 1400 * 1024}
        images = {}
        reader = await request.multipart()
        async for part in reader:
            name = getattr(part, 'name', None)
            if name not in limits or name in images:
                raise ValueError('只接受一张彩色 JPEG 和一张深度 PNG')
            contents = bytearray()
            while chunk := await part.read_chunk():
                contents.extend(chunk)
                if len(contents) > limits[name]:
                    raise ValueError('图像超过上传限制')
            images[name] = bytes(contents)
        if len(images) != len(limits):
            raise ValueError('请同时上传彩色 JPEG 和深度 PNG')
        if session.mapping.calibration is not calibration:
            raise web.HTTPConflict(text='相机标定已更新，请重新上传配准图像')
        return web.json_response(await run(session, _add_depth, session, images, units_per_m), headers=NO_STORE)

    async def action(request):
        raw = await request.read()
        if len(raw) > 16 * 1024:
            raise ValueError('地图文件超过 16 KB')
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError('地图指令格式无效')
        session = session_for(request)
        mapping = session.mapping
        command = body.get('action')
        if command == 'calibrate':
            result = await run(session, mapping.calibrate)
            session.visual = None
            session.obstacles = None
        elif command == 'discard_sample':
            result = mapping.discard_sample()
        elif command == 'clear_map':
            mapping.clear_map()
            result = mapping.snapshot('idle')
        elif command == 'clear_visual':
            session.visual = None
            result = mapping.snapshot('visual_idle')
        elif command == 'clear_calibration':
            mapping.clear_calibration()
            session.visual = None
            session.obstacles = None
            result = mapping.snapshot('need_calibration')
        elif command == 'export':
            result = mapping.export()
        elif command == 'restore':
            result = mapping.restore(body.get('map'))
            session.visual = None
            session.obstacles = None
        elif command == 'clear_depth':
            session.obstacles = None
            result = {'cleared': True}
        elif command == 'depth_route':
            if session.obstacles is None:
                raise ValueError('请先建立障碍地图')
            path = await run(session, route, session.obstacles, body.get('start'), body.get('goal'), body.get('clearance_cm'))
            result = {'path': path}
        else:
            raise ValueError('地图指令无效')
        return web.json_response(result, headers=NO_STORE)

    async def printable(request):
        return web.Response(text=print_sheet(request.match_info['kind']), content_type='text/html',
                            headers={'X-Frame-Options': 'DENY'})

    app.router.add_post(PREFIX + '/session', new_session)
    app.router.add_post(PREFIX + '/frame', frame)
    app.router.add_post(PREFIX + '/depth', depth)
    app.router.add_post(PREFIX + '/action', action)
    app.router.add_get(PREFIX + '/print/{kind}', printable)
