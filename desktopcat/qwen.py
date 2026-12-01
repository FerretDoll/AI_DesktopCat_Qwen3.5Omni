"""Qwen realtime sessions for the classroom and the manual device rehearsal."""

import asyncio
import base64
import json
import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp
from aiohttp import web
from . import ai_settings

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'web'
ENV_PATH = ai_settings.ENV_PATH

DEFAULT_MODEL = ai_settings.REALTIME_MODEL
LEGACY_MODELS = {'qwen3.5-omni-plus-realtime', 'qwen3.5-omni-flash-realtime'}
OLD_HOSTS = ai_settings.PUBLIC_HOSTS
BEIJING_SUFFIX = ai_settings.BEIJING_SUFFIX
REALTIME_PATH = ai_settings.REALTIME_PATH
INPUT_RATE = 16000
OUTPUT_RATE = 24000
MAX_PCM_TURN = INPUT_RATE * 2 * 8
MAX_PCM_MESSAGE = 64 * 1024
MAX_JPEG_ENCODED = 256 * 1024
CONFIG_KEYS = (
    'DASHSCOPE_API_KEY',
    'DASHSCOPE_WORKSPACE_ID',
    'QWEN_REALTIME_MODEL',
    'QWEN_REALTIME_VOICE',
    'QWEN_REALTIME_WS_URL',
    'QWEN_REALTIME_TRANSCRIPTION_MODEL',
    'QWEN_REALTIME_READY_TIMEOUT',
    'QWEN_REALTIME_API_KEY',
    'CLASSROOM_REALTIME_API_KEY',
    'CLASSROOM_REALTIME_MODEL',
    'CLASSROOM_REALTIME_VOICE',
    'CLASSROOM_REALTIME_URL',
    'CLASSROOM_REALTIME_ASR',
)
WORKSPACE_ID = ai_settings.SPACE_ID
TURN_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
CONTROL_EVENTS = {
    'session.created',
    'session.updated',
    'input_audio_buffer.committed',
    'input_audio_buffer.cleared',
}
INSTRUCTIONS = (
    '你是知学侠的成人设备联调助手。正在说话的是讲解员本人，画面里只有教学道具，没有儿童。'
    '请用简短口语中文回答。先说你听到的话和看到的道具，再回应追问。'
    '不要索取姓名、联系方式、住址或其他身份信息。'
)

_bridges = set()


class UserError(Exception):
    pass


@dataclass(frozen=True)
class RealtimeSettings:
    ready: bool
    reason: str
    model: str
    url: str
    key: str
    voice: str
    workspace_id: str
    workspace_bound: bool
    legacy: bool
    transcription_model: str
    ready_timeout: float

    def __repr__(self):
        return (
            f'RealtimeSettings(ready={self.ready}, model={self.model!r}, '
            f'legacy={self.legacy}, workspace_bound={self.workspace_bound}, '
            f'key_configured={bool(self.key)})'
        )

    def public(self):
        return {
            'ready': self.ready,
            'reason': self.reason,
            'model': self.model,
            'mode': 'manual',
            'voice': self.voice,
            'input_sample_rate': INPUT_RATE,
            'output_sample_rate': OUTPUT_RATE,
            'workspace_bound': self.workspace_bound,
            'legacy': self.legacy,
            'key_configured': bool(self.key),
            'region': 'legacy' if self.legacy else 'cn-beijing',
        }


def _blank(reason, model=DEFAULT_MODEL, *, key='', voice='Tina', legacy=False):
    return RealtimeSettings(
        ready=False,
        reason=reason,
        model=model,
        url='',
        key=key,
        voice=voice or 'Tina',
        workspace_id='',
        workspace_bound=False,
        legacy=legacy,
        transcription_model='qwen3-asr-flash-realtime',
        ready_timeout=10.0,
    )


def _timeout(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 10.0
    if number <= 0:
        return 10.0
    return min(number, 60.0)


def _workspace_label(host):
    host = (host or '').lower().rstrip('.')
    if not host.endswith(BEIJING_SUFFIX):
        return ''
    label = host[:-len(BEIJING_SUFFIX)]
    if WORKSPACE_ID.fullmatch(label):
        return label
    return ''


def _apply_workspace(url, workspace_id):
    if '{WorkspaceId}' in url:
        if not workspace_id:
            return ''
        url = url.replace('{WorkspaceId}', workspace_id)
    return url


def load_settings(environ=None, env_path=None, *, classroom=False):
    """Resolve the realtime endpoint. Shell values override the .env file."""
    environ = os_environ() if environ is None else environ
    path = ENV_PATH if env_path is None else Path(env_path)
    cfg = ai_settings.read_values(path, environ, CONFIG_KEYS)
    key_name = 'CLASSROOM_REALTIME_API_KEY' if classroom else 'QWEN_REALTIME_API_KEY'
    key = cfg.get(key_name) or cfg.get('DASHSCOPE_API_KEY', '')
    voice = cfg.get('QWEN_REALTIME_VOICE') or 'Tina'
    model = cfg.get('QWEN_REALTIME_MODEL', '')
    raw_url = cfg.get('QWEN_REALTIME_WS_URL', '')
    workspace_id = cfg.get('DASHSCOPE_WORKSPACE_ID', '')
    if classroom:
        model = cfg.get('CLASSROOM_REALTIME_MODEL') or DEFAULT_MODEL
        voice = cfg.get('CLASSROOM_REALTIME_VOICE') or ('Ethan' if model in LEGACY_MODELS else 'Tina')
        raw_url = cfg.get('CLASSROOM_REALTIME_URL') or raw_url
        # Prefer the dedicated Beijing endpoint. The public Beijing gateway
        # also serves this exact model for the exhibition account.
        public_url = 'wss://dashscope.aliyuncs.com' + REALTIME_PATH
        if not raw_url or (not cfg.get('CLASSROOM_REALTIME_URL') and raw_url.rstrip('/') == public_url):
            raw_url = '' if workspace_id else public_url
    if workspace_id and not WORKSPACE_ID.fullmatch(workspace_id):
        return _blank('业务空间 ID 无效', model or DEFAULT_MODEL, key=key, voice=voice)
    timeout = _timeout(cfg.get('QWEN_REALTIME_READY_TIMEOUT', '10'))
    transcription = cfg.get('QWEN_REALTIME_TRANSCRIPTION_MODEL') or 'qwen3-asr-flash-realtime'
    if classroom:
        transcription = cfg.get('CLASSROOM_REALTIME_ASR') or (
            'gummy-realtime-v1' if model in LEGACY_MODELS else 'qwen3-asr-flash-realtime')

    if raw_url:
        target = _apply_workspace(raw_url, workspace_id)
        if not target or '{WorkspaceId}' in target:
            return _blank('北京 3.8 需要绑定业务空间。请填写 DASHSCOPE_WORKSPACE_ID，或把 QWEN_REALTIME_WS_URL 写成该空间的专属域名。', model or DEFAULT_MODEL, key=key, voice=voice)
        parts = urlsplit(target)
        host = (parts.hostname or '').lower()
        label = _workspace_label(host)
        legacy = model in LEGACY_MODELS and host in OLD_HOSTS
        if parts.scheme != 'wss' or parts.username or parts.password:
            return _blank('实时地址需要使用不带账号的 wss 地址', model or DEFAULT_MODEL, key=key, voice=voice)
        if host in OLD_HOSTS:
            if not legacy and not (classroom and host == 'dashscope.aliyuncs.com'):
                return _blank('当前模型不能使用旧域名。北京 3.8 必须绑定业务空间；只有同时写明 3.5 模型和旧域名时才走原地址。', model or DEFAULT_MODEL, key=key, voice=voice)
            chosen_model = model
            bound = False
            space = ''
        elif label:
            chosen_model = model or DEFAULT_MODEL
            bound = True
            space = label
        else:
            return _blank('实时地址不是北京业务空间域名，也不是已显式配置的 3.5 旧域名。', model or DEFAULT_MODEL, key=key, voice=voice)
        ready_url = urlunsplit((parts.scheme, parts.netloc, parts.path or REALTIME_PATH, '', ''))
    else:
        chosen_model = model or DEFAULT_MODEL
        legacy = False
        if not workspace_id:
            reason = '北京 3.8 需要绑定业务空间。请填写 DASHSCOPE_WORKSPACE_ID，或把 QWEN_REALTIME_WS_URL 写成该空间的专属域名。'
            if model in LEGACY_MODELS:
                reason = '未绑定业务空间。若要使用 3.5 与旧域名，请同时设置 QWEN_REALTIME_MODEL 和 QWEN_REALTIME_WS_URL。'
            return _blank(reason, chosen_model, key=key, voice=voice)
        space = workspace_id
        bound = True
        ready_url = f'wss://{workspace_id}{BEIJING_SUFFIX}{REALTIME_PATH}'

    if not key:
        blank = _blank('未设置 DASHSCOPE_API_KEY', chosen_model, key='', voice=voice, legacy=legacy)
        return RealtimeSettings(
            ready=False, reason=blank.reason, model=chosen_model, url='', key='', voice=voice,
            workspace_id='', workspace_bound=bound, legacy=legacy,
            transcription_model='qwen3-asr-flash-realtime', ready_timeout=timeout,
        )
    if not classroom and chosen_model.startswith('qwen3.8') and transcription == 'gummy-realtime-v1':
        transcription = 'qwen3-asr-flash-realtime'
    return RealtimeSettings(
        ready=True,
        reason='',
        model=chosen_model,
        url=ready_url,
        key=key,
        voice=voice,
        workspace_id=space if bound else '',
        workspace_bound=bound,
        legacy=legacy,
        transcription_model=transcription,
        ready_timeout=timeout,
    )


def os_environ():
    import os
    return os.environ


def redact(text, settings):
    out = '' if text is None else str(text)
    for secret in (getattr(settings, 'key', ''), getattr(settings, 'workspace_id', '')):
        if secret and len(secret) >= 4:
            out = out.replace(secret, '[redacted]')
    out = re.sub(r'Bearer\s+\S+', 'Bearer [redacted]', out, flags=re.IGNORECASE)
    out = re.sub(r'sk-[A-Za-z0-9_-]+', '[redacted]', out)
    return out


def public_error(event, settings):
    err = event.get('error', event) if isinstance(event, dict) else event
    if isinstance(err, dict):
        text = ' '.join(str(err.get(name, '')) for name in ('type', 'code', 'message'))
    else:
        text = str(err)
    lowered = text.lower()
    if any(token in lowered for token in ('invalid api key', 'unauthorized', 'forbidden')):
        message = '云端鉴权失败，请检查服务端密钥配置'
    elif 'model not found' in lowered:
        message = '当前业务空间没有这个实时模型'
    elif 'image before' in lowered or 'append image' in lowered:
        message = '图像需要在本轮语音之后发送'
    elif 'empty' in lowered and 'buffer' in lowered:
        message = '还没有收到语音，请先说话再发送'
    elif 'quota' in lowered or 'insufficient' in lowered:
        message = '云端额度不足，请稍后再试'
    else:
        message = '云端返回错误'
    log.warning('upstream error: %s', redact(text, settings)[:300])
    return redact(message, settings)


def with_model(url, model):
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query['model'] = model
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))


def session_update(settings):
    voice = settings.voice or 'Tina'
    audio_input = {'type': 'pcm', 'sample_rate': INPUT_RATE}
    if settings.model.startswith('qwen3.8'):
        audio_input.update({
            'sample_format': 's16le',
            'channels': 1,
            'packing': 'interleaved',
            'channel_layout': 'mono',
        })
    transcription = settings.transcription_model
    return {
        'type': 'session.update',
        'session': {
            'modalities': ['text', 'audio'],
            'voice': voice,
            'instructions': INSTRUCTIONS,
            'turn_detection': None,
            'input_audio_transcription': {'model': transcription},
            'audio': {
                'input': {'format': audio_input},
                'output': {
                    'voice': voice,
                    'format': {'type': 'pcm', 'sample_rate': OUTPUT_RATE},
                },
            },
        },
    }


def _b64(value, limit):
    if not isinstance(value, str) or not value.strip():
        raise UserError('数据无效')
    compact = ''.join(value.split())
    if len(compact) > limit:
        raise UserError('数据过大')
    try:
        return base64.b64decode(compact, validate=True)
    except Exception as exc:
        raise UserError('数据无法解码') from exc


def decode_pcm(value):
    raw = _b64(value, MAX_PCM_MESSAGE * 2)
    if not raw or len(raw) > MAX_PCM_MESSAGE or len(raw) % 2:
        raise UserError('语音格式无效，需要 16 kHz 单声道 PCM16')
    return raw


def decode_jpeg(value):
    if not isinstance(value, str) or not value.strip():
        raise UserError('图片需要是 256KB 以内的 JPEG')
    compact = ''.join(value.split())
    if len(compact) > MAX_JPEG_ENCODED:
        raise UserError('图片需要是 256KB 以内的 JPEG')
    try:
        raw = base64.b64decode(compact, validate=True)
    except Exception as exc:
        raise UserError('图片需要是 256KB 以内的 JPEG') from exc
    if not raw.startswith(b'\xff\xd8'):
        raise UserError('图片需要是 256KB 以内的 JPEG')
    return raw


class Bridge:
    control_events = CONTROL_EVENTS
    configure = staticmethod(session_update)

    def __init__(self, browser, settings):
        self.browser = browser
        self.settings = settings
        self.http = None
        self.upstream = None
        self.reader = None
        self.inbox = asyncio.Queue()
        self.lock = asyncio.Lock()
        self.phase = 'closed'
        self.turn_id = None
        self.audio_bytes = 0
        self.pending_image = None
        self.epoch = 0
        self.waiting = 0
        self._closing = False
        _bridges.add(self)

    async def emit(self, payload):
        if self._closing or self.browser.closed:
            return
        try:
            await self.browser.send_str(json.dumps(payload, ensure_ascii=False))
        except (ConnectionError, RuntimeError):
            if not self._closing:
                asyncio.create_task(self.close())

    async def fail(self, message, turn_id=None):
        body = {'type': 'error', 'message': redact(message, self.settings)}
        if turn_id:
            body['turn_id'] = turn_id
        await self.emit(body)

    async def handle(self, data):
        if not isinstance(data, dict):
            await self.fail('消息格式无效')
            return
        turn_id = data.get('turn_id')
        try:
            kind = data.get('type')
            if kind == 'session.start':
                await self._start(data)
            elif kind == 'turn.begin':
                await self._begin(data)
            elif kind == 'audio.append':
                await self._audio(data)
            elif kind == 'image.append':
                await self._image(data)
            elif kind == 'turn.commit':
                await self._commit(data)
            elif kind == 'turn.cancel':
                await self._cancel(data)
            elif kind == 'session.end':
                await self._end()
            else:
                raise UserError('无法识别的联调消息')
        except UserError as exc:
            await self.fail(str(exc), turn_id if isinstance(turn_id, str) else None)

    def check_start(self, data):
        if data.get('confirm_self') is not True or data.get('confirm_props') is not True:
            raise UserError('请先确认说话的是讲解员本人，并且画面里只有道具')
    async def _start(self, data):
        self.check_start(data)
        async with self.lock:
            if self.phase != 'closed':
                raise UserError('联调已经开始')
            self.phase = 'connecting'
        try:
            await self._open_upstream()
        except UserError:
            await self._close_upstream()
            async with self.lock:
                self.phase = 'closed'
            raise
        except Exception as exc:
            await self._close_upstream()
            async with self.lock:
                self.phase = 'closed'
            log.warning('upstream connect failed: %s', redact(str(exc), self.settings)[:300])
            raise UserError('无法连接云端，请检查网络和业务空间配置') from None
        await self.emit({
            'type': 'session.ready',
            'model': self.settings.model,
            'voice': self.settings.voice,
            'input_sample_rate': INPUT_RATE,
            'output_sample_rate': OUTPUT_RATE,
        })

    async def _open_upstream(self):
        if not self.settings.ready:
            raise UserError(self.settings.reason or '云端配置未就绪')
        headers = {'Authorization': f'Bearer {self.settings.key}'}
        if self.settings.workspace_id:
            headers['X-DashScope-WorkSpace'] = self.settings.workspace_id
        self.http = aiohttp.ClientSession(trust_env=False)
        ws_timeout = getattr(aiohttp, 'ClientWSTimeout', None)
        timeout = ws_timeout(ws_receive=None, ws_close=5) if ws_timeout else 10
        self.upstream = await self.http.ws_connect(
            with_model(self.settings.url, self.settings.model),
            headers=headers,
            heartbeat=20,
            autoping=True,
            timeout=timeout,
        )
        self.reader = asyncio.create_task(self._read())
        await self._wait('session.created', self.settings.ready_timeout)
        await self._send(self.configure(self.settings))
        await self._wait('session.updated', self.settings.ready_timeout)
        async with self.lock:
            if not self._closing:
                self.phase = 'idle'

    async def _send(self, event):
        if self.upstream is None or self.upstream.closed:
            raise UserError('云端连接已断开')
        payload = dict(event)
        payload['event_id'] = 'event_' + uuid.uuid4().hex
        try:
            await self.upstream.send_str(json.dumps(payload, ensure_ascii=False))
        except UserError:
            raise
        except Exception as exc:
            log.warning('upstream send failed: %s', redact(str(exc), self.settings)[:300])
            raise UserError('云端连接已断开') from None

    async def _wait(self, expected, timeout):
        self.waiting += 1
        try:
            event = await asyncio.wait_for(self.inbox.get(), timeout)
        except asyncio.TimeoutError as exc:
            self._drain_inbox()
            raise UserError('云端响应超时，本轮已取消') from exc
        finally:
            self.waiting -= 1
        if event is None:
            raise UserError('云端连接已断开')
        if event.get('type') == 'error':
            raise UserError(public_error(event, self.settings))
        if event.get('type') != expected:
            self._drain_inbox()
            raise UserError('云端事件顺序异常')
        return event

    def _drain_inbox(self):
        while True:
            try:
                self.inbox.get_nowait()
            except asyncio.QueueEmpty:
                return

    async def _read(self):
        try:
            async for msg in self.upstream:
                # Stop on close/ping control frames. Calling receive() again while
                # close() is waiting would deadlock the websocket.
                if msg.type != aiohttp.WSMsgType.TEXT:
                    break
                try:
                    event = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get('type')
                if kind == 'error':
                    if self.waiting:
                        await self.inbox.put(event)
                    else:
                        await self._fail_upstream(event)
                elif kind in self.control_events:
                    await self.inbox.put(event)
                else:
                    await self._on_stream(event)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if not self._closing:
                log.warning('upstream read failed: %s', redact(str(exc), self.settings)[:300])
        finally:
            if not self._closing and self.phase not in {'connecting', 'closed'}:
                await self.inbox.put(None)
                if self.waiting == 0:
                    await self.fail('云端连接已断开')
                    async with self.lock:
                        self.phase = 'idle'
                        self.turn_id = None
                        self.pending_image = None
                        self.audio_bytes = 0

    async def _fail_upstream(self, event):
        message = public_error(event, self.settings)
        async with self.lock:
            turn_id = self.turn_id
            self.phase = 'idle'
            self.turn_id = None
            self.pending_image = None
            self.audio_bytes = 0
        await self.fail(message, turn_id)

    async def _on_stream(self, event):
        kind = event.get('type')
        async with self.lock:
            if self._closing or self.phase == 'closed':
                return
            turn_id = self.turn_id
            phase = self.phase
            if phase == 'cancelled':
                if kind == 'response.done':
                    self.phase = 'idle'
                    self.turn_id = None
                    self.pending_image = None
                    self.audio_bytes = 0
                return
            if kind == 'response.done':
                self.phase = 'idle'
                self.turn_id = None
                self.pending_image = None
                self.audio_bytes = 0
        if phase == 'cancelled' or not turn_id:
            return
        if kind == 'response.created':
            await self.emit({'type': 'response.started', 'turn_id': turn_id})
        elif kind in ('response.audio_transcript.delta', 'response.text.delta'):
            delta = event.get('delta') or ''
            if delta:
                channel = 'audio_transcript' if kind == 'response.audio_transcript.delta' else 'text'
                await self.emit({'type': 'response.text', 'turn_id': turn_id, 'delta': delta, 'channel': channel})
        elif kind == 'response.audio.delta':
            delta = event.get('delta') or ''
            if delta:
                await self.emit({'type': 'response.audio', 'turn_id': turn_id, 'pcm24_b64': delta})
        elif kind == 'conversation.item.input_audio_transcription.completed':
            text = (event.get('transcript') or '').strip()
            if text:
                await self.emit({'type': 'input.transcript', 'turn_id': turn_id, 'text': text, 'final': True})
        elif kind == 'conversation.item.input_audio_transcription.delta':
            text = event.get('text') or ''
            if text:
                await self.emit({'type': 'input.transcript', 'turn_id': turn_id, 'text': text, 'final': False})
        elif kind == 'response.done':
            status = (event.get('response') or {}).get('status') or 'completed'
            if status == 'failed':
                await self.fail('这一轮没有生成回复', turn_id)
            await self.emit({'type': 'response.done', 'turn_id': turn_id, 'status': status})

    async def _begin(self, data):
        turn_id = data.get('turn_id')
        if not isinstance(turn_id, str) or not TURN_ID.fullmatch(turn_id):
            raise UserError('轮次编号无效')
        async with self.lock:
            if self.phase != 'idle':
                raise UserError('上一轮还没有结束')
            self.phase = 'open'
            self.turn_id = turn_id
            self.audio_bytes = 0
            self.pending_image = None
        await self.emit({'type': 'turn.opened', 'turn_id': turn_id})

    async def _audio(self, data):
        turn_id = data.get('turn_id')
        raw = decode_pcm(data.get('pcm16_b64'))
        async with self.lock:
            if self.phase != 'open' or turn_id != self.turn_id:
                raise UserError('这段语音不属于当前轮次')
            if self.audio_bytes + len(raw) > MAX_PCM_TURN:
                self.phase = 'idle'
                self.turn_id = None
                self.pending_image = None
                self.audio_bytes = 0
                overflow = True
            else:
                self.audio_bytes += len(raw)
                overflow = False
        if overflow:
            await self._clear_upstream()
            raise UserError('这一轮太长了，请缩短到 8 秒内再试')
        await self._send({'type': 'input_audio_buffer.append', 'audio': base64.b64encode(raw).decode('ascii')})

    async def _image(self, data):
        turn_id = data.get('turn_id')
        raw = decode_jpeg(data.get('jpeg_b64'))
        async with self.lock:
            if self.phase != 'open' or turn_id != self.turn_id:
                raise UserError('这张图片不属于当前轮次')
            self.pending_image = raw

    async def _commit(self, data):
        turn_id = data.get('turn_id')
        async with self.lock:
            if self.phase != 'open' or turn_id != self.turn_id:
                raise UserError('这一轮不能发送')
            if self.audio_bytes <= 0:
                self.phase = 'idle'
                self.turn_id = None
                self.pending_image = None
                raise UserError('还没有收到语音，请先说话再发送')
            image = self.pending_image
            self.pending_image = None
            self.phase = 'committing'
            epoch = self.epoch
        try:
            if image is not None:
                await self._send({'type': 'input_image_buffer.append', 'image': base64.b64encode(image).decode('ascii')})
            await self._send({'type': 'input_audio_buffer.commit'})
            await self._wait('input_audio_buffer.committed', self.settings.ready_timeout)
            async with self.lock:
                if self._closing or self.epoch != epoch or self.turn_id != turn_id or self.phase != 'committing':
                    return
                self.phase = 'responding'
            await self._send({'type': 'response.create', 'response': {'modalities': ['text', 'audio']}})
        except UserError:
            await self._abandon(turn_id)
            raise

    async def _cancel(self, data):
        turn_id = data.get('turn_id')
        async with self.lock:
            if turn_id and turn_id != self.turn_id:
                return
            phase = self.phase
            current = self.turn_id
            if phase == 'responding':
                self.phase = 'cancelled'
            elif phase in {'open', 'committing'}:
                self.phase = 'idle'
                self.turn_id = None
                self.pending_image = None
                self.audio_bytes = 0
            else:
                return
        if phase == 'responding':
            try:
                await self._send({'type': 'response.cancel'})
            except UserError:
                pass
        elif phase in {'open', 'committing'}:
            await self._clear_upstream()
        await self.emit({'type': 'response.done', 'turn_id': current, 'status': 'cancelled'})

    async def _end(self):
        await self.emit({'type': 'session.closed'})
        await self.close()

    async def _abandon(self, turn_id):
        async with self.lock:
            if self.turn_id != turn_id:
                return
            self.phase = 'idle'
            self.turn_id = None
            self.pending_image = None
            self.audio_bytes = 0
        await self._clear_upstream()

    async def _clear_upstream(self):
        if self.upstream is None or self.upstream.closed:
            return
        try:
            await self._send({'type': 'input_audio_buffer.clear'})
        except UserError:
            return

    async def _close_upstream(self):
        reader = self.reader
        upstream = self.upstream
        http = self.http
        self.reader = None
        self.upstream = None
        self.http = None
        # Cancel the reader before closing. aiohttp waits for the in-flight
        # receive() to finish, and that receive is this task.
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
            try:
                await reader
            except (asyncio.CancelledError, Exception):
                pass
        if upstream is not None and not upstream.closed:
            try:
                await upstream.close()
            except Exception:
                pass
        if http is not None and not http.closed:
            await http.close()
        self._drain_inbox()

    async def close(self):
        if self._closing:
            return
        self._closing = True
        self.epoch += 1
        async with self.lock:
            self.phase = 'closed'
            self.turn_id = None
            self.pending_image = None
            self.audio_bytes = 0
        _bridges.discard(self)
        await self.inbox.put(None)
        await self._close_upstream()


class DuplexBridge(Bridge):
    """Audio-only server VAD for the presenter's on-stage conversation."""
    control_events = {'session.created', 'session.updated'}

    def check_start(self, data):
        if data.get('confirm_self') is not True:
            raise UserError('请先确认由讲解员本人使用云端语音。')

    @staticmethod
    def configure(settings):
        update = session_update(settings)
        update['session'].update(
            instructions='你是正在和成年讲解员做早教演示的小猫知学侠。用明亮、温柔的普通话和眼前的人聊天。'
                         '好奇时句尾稍微扬起，猜对时让人听出笑意，安慰时轻一点、慢一点。'
                         '自然停顿，每次一两句就等对方接话，偶尔轻声喵一下。'
                         '儿歌可以轻快地唱，古诗按诗句换气。也可以猜谜和玩成语接龙。'
                         '不要索取个人信息。你只能听见声音。',
            turn_detection={'type': 'server_vad', 'threshold': 0.5, 'silence_duration_ms': 650},
        )
        return update

    async def handle(self, data):
        if isinstance(data, dict) and data.get('type') in ('session.start', 'session.end'):
            return await super().handle(data)
        try:
            if self.phase != 'idle' or not isinstance(data, dict) or data.get('type') != 'audio.append':
                raise UserError('语音会话尚未就绪。')
            decode_pcm(data.get('pcm16_b64'))
            await self._send({'type': 'input_audio_buffer.append', 'audio': data['pcm16_b64']})
        except UserError as exc:
            await self.fail(str(exc))

    async def _on_stream(self, event):
        kind = event.get('type', '')
        item = event.get('item_id') or ''
        response = event.get('response_id') or (event.get('response') or {}).get('id', '')
        if kind == 'response.created':
            self.active_response = response
        elif kind == 'response.done':
            if getattr(self, 'active_response', '') == response:
                self.active_response = ''
        elif kind not in {
            'input_audio_buffer.speech_started', 'input_audio_buffer.speech_stopped',
            'conversation.item.input_audio_transcription.delta', 'conversation.item.input_audio_transcription.completed',
            'response.audio.delta', 'response.audio_transcript.delta', 'response.audio_transcript.done',
            'response.text.delta', 'response.text.done',
        }:
            return
        packet = {'type': kind, 'item_id': item, 'response_id': response}
        for field in ('delta', 'text', 'stash', 'transcript'):
            if isinstance(event.get(field), str):
                packet[field] = event[field]
        await self.emit(packet)
        if kind == 'input_audio_buffer.speech_started' and getattr(self, 'active_response', ''):
            # The service may already have cancelled generation on VAD. The UI also
            # stops buffered PCM immediately and ignores late chunks for that ID.
            self.active_response = ''
            await self._send({'type': 'response.cancel'})

    async def _fail_upstream(self, event):
        code = str((event.get('error') or {}).get('code') or '').lower()
        message = str((event.get('error') or {}).get('message') or '').lower()
        if 'cancel' in code + message and ('no active' in message or 'not_active' in code):
            return
        await super()._fail_upstream(event)


async def teacher_page(_request):
    return web.FileResponse(WEB / 'teacher-realtime.html')


def request_settings(request):
    source = getattr(request, 'app', {}).get(ai_settings.SETTINGS_FILE)
    if request.path == '/ws/classroom/duplex' or request.query.get('profile') == 'classroom':
        return load_settings(env_path=source, classroom=True)
    if request.query.get('profile') == 'legacy':
        return load_settings(environ={
            **os_environ(),
            'QWEN_REALTIME_MODEL': 'qwen3.5-omni-plus-realtime',
            'QWEN_REALTIME_WS_URL': 'wss://dashscope.aliyuncs.com/api-ws/v1/realtime',
            'QWEN_REALTIME_VOICE': 'Ethan',
            'QWEN_REALTIME_TRANSCRIPTION_MODEL': 'gummy-realtime-v1',
            'DASHSCOPE_WORKSPACE_ID': '',
        }, env_path=source)
    return load_settings(env_path=source)


async def teacher_status(request):
    status = request_settings(request).public()
    if request.query.get('profile') == 'classroom':
        status['mode'] = 'server_vad'
    return web.json_response(status)


async def teacher_ws(request):
    socket = web.WebSocketResponse(heartbeat=20, max_msg_size=2_000_000)
    await socket.prepare(request)
    duplex = request.path == '/ws/classroom/duplex'
    bridge = (DuplexBridge if duplex else Bridge)(socket, request_settings(request))
    await bridge.emit({'type': 'status', **bridge.settings.public(), 'mode': 'server_vad' if duplex else 'manual'})
    try:
        async for msg in socket:
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    await bridge.fail('消息格式无效')
                    continue
                await bridge.handle(data)
            elif msg.type == aiohttp.WSMsgType.ERROR:
                break
    finally:
        await bridge.close()
    return socket


async def close_bridges(_app):
    await asyncio.gather(*(bridge.close() for bridge in list(_bridges)), return_exceptions=True)


def register(app):
    app.router.add_get('/teacher-realtime', teacher_page)
    app.router.add_get('/api/teacher/realtime/status', teacher_status)
    app.router.add_get('/ws/teacher/realtime', teacher_ws)
    app.router.add_get('/ws/classroom/duplex', teacher_ws)
    app.on_cleanup.append(close_bridges)
    return app
