"""Qwen duplex voice and video for the classroom."""

import asyncio
import base64
import io
import json
import logging
import os
import re
import uuid
import wave
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp
import numpy as np
from aiohttp import web
from . import ai_settings, facts, safety
from .synthesis import CHILD_MODEL, CHILD_STYLE, CHILD_VOICES, PREVIEW_TEXT, synthesis_settings, synthesize
from upload_facial_expression.integrated.server.spoken_text import VOICE_STYLE, ReplyCaptions, spoken_text

log = logging.getLogger(__name__)

ENV_PATH = ai_settings.ENV_PATH

DEFAULT_MODEL = ai_settings.REALTIME_MODEL
LEGACY_MODELS = {'qwen3.5-omni-plus-realtime', 'qwen3.5-omni-flash-realtime'}
OLD_HOSTS = ai_settings.PUBLIC_HOSTS
BEIJING_SUFFIX = ai_settings.BEIJING_SUFFIX
REALTIME_PATH = ai_settings.REALTIME_PATH
INPUT_RATE = 16000
VOICE_FRAME_SAMPLES = INPUT_RATE // 50
VOICE_FRAME_BYTES = VOICE_FRAME_SAMPLES * 2
VOICE_WINDOW = np.sqrt(np.hanning(VOICE_FRAME_SAMPLES + 1)[:-1])
MIN_LOCAL_VOICE_BYTES = round(INPUT_RATE * 2 * 0.14)
MIN_NOISE_FRAMES = 8
OUTPUT_RATE = 24000
MAX_PCM_MESSAGE = 64 * 1024
MAX_JPEG_ENCODED = 256 * 1024


CONFIG_KEYS = (
    'DASHSCOPE_API_KEY',
    'DASHSCOPE_WORKSPACE_ID',
    'QWEN_REALTIME_WS_URL',
    'QWEN_REALTIME_READY_TIMEOUT',
    'CLASSROOM_REALTIME_API_KEY',
    'CLASSROOM_REALTIME_MODEL',
    'CLASSROOM_REALTIME_VOICE',
    'CLASSROOM_REALTIME_URL',
    'CLASSROOM_REALTIME_ASR',
    'QWEN_TTS_VOICE',
)
WORKSPACE_ID = ai_settings.SPACE_ID
SAMPLE_VOICES = {'Tina', 'Momo', 'Raymond', 'Cici', 'longanlingxin', *CHILD_VOICES}


def _denoise_live_pcm(pcm, noise_power):
    if noise_power is None or not pcm:
        return pcm
    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32)
    hop = VOICE_FRAME_SAMPLES // 2
    padded = np.pad(samples, (hop, hop + (-samples.size % hop)))
    frames = np.lib.stride_tricks.sliding_window_view(padded, VOICE_FRAME_SAMPLES)[::hop]
    spectrum = np.fft.rfft(frames * VOICE_WINDOW, axis=1)
    power = np.abs(spectrum) ** 2
    gain = np.maximum(0.08, 1.0 - 2.5 * noise_power / np.maximum(power, 1.0))
    filtered_frames = np.fft.irfft(spectrum * gain, n=VOICE_FRAME_SAMPLES, axis=1) * VOICE_WINDOW
    # Overlap two 10 ms phases so both sides of each frame retain a smooth edge.
    output = np.zeros_like(padded)
    for phase in range(2):
        tiles = filtered_frames[phase::2].ravel()
        start = phase * hop
        output[start:start + tiles.size] += tiles
    return np.rint(output[hop:hop + samples.size]).clip(-32768, 32767).astype('<i2').tobytes()


def video_voices(settings):
    """Curated Mandarin voices from the Model Studio Omni voice list."""
    voices = {}
    if settings.tts_url or not settings.ready:
        voices.update(CHILD_VOICES)
    if settings.model.startswith(('qwen3.8-omni-', 'qwen3.5-omni-')):
        voices.update(Tina='甜甜 · 温暖', Momo='茉兔 · 俏皮', Raymond='林川野 · 清亮')
    if settings.model.startswith('qwen3.8-omni-'):
        voices.update(Cici='绵绵 · 活泼', longanlingxin='龙安灵心 · 轻柔')
    elif settings.model.startswith('qwen3.5-omni-'):
        voices.update(Ethan='晨煦 · 阳光', Sunnybobi='知芝 · 爽朗')
    voices.setdefault(settings.voice, settings.voice)
    return voices

_bridges = set()


class UserError(Exception):
    pass


class UpstreamRejected(UserError):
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
    tts_url: str = ''
    tts_key: str = ''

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
            'mode': 'server_vad',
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


def load_settings(environ=None, env_path=None, *, video=False):
    """Resolve the settings shared by classroom speech and video calls."""
    path = ENV_PATH if env_path is None else Path(env_path)
    cfg = ai_settings.read_values(path, os.environ if environ is None else environ, CONFIG_KEYS)
    key = cfg.get('CLASSROOM_REALTIME_API_KEY') or cfg.get('DASHSCOPE_API_KEY', '')
    model = cfg.get('CLASSROOM_REALTIME_MODEL') or DEFAULT_MODEL
    voice = cfg.get('CLASSROOM_REALTIME_VOICE') or ('Ethan' if model in LEGACY_MODELS else 'Tina')
    tts_url = tts_key = ''
    if video:
        try:
            tts_url, tts_key, _, _ = synthesis_settings(path, environ)
        except ValueError:
            pass
        if not cfg.get('CLASSROOM_REALTIME_VOICE'):
            voice = cfg.get('QWEN_TTS_VOICE') or (ai_settings.TTS_VOICE if tts_url else voice)
    if voice in CHILD_VOICES and not tts_url:
        voice = 'Tina'
    transcription = cfg.get('CLASSROOM_REALTIME_ASR') or (
        'gummy-realtime-v1' if model in LEGACY_MODELS else 'qwen3-asr-flash-realtime')
    workspace_id = cfg.get('DASHSCOPE_WORKSPACE_ID', '')
    if workspace_id and not WORKSPACE_ID.fullmatch(workspace_id):
        return _blank('业务空间 ID 无效', model, key=key, voice=voice)

    public_url = 'wss://dashscope.aliyuncs.com' + REALTIME_PATH
    inherited_url = cfg.get('QWEN_REALTIME_WS_URL', '').rstrip('/')
    raw_url = cfg.get('CLASSROOM_REALTIME_URL') or inherited_url
    if not raw_url or (not cfg.get('CLASSROOM_REALTIME_URL') and inherited_url == public_url):
        raw_url = f'wss://{workspace_id}{BEIJING_SUFFIX}{REALTIME_PATH}' if workspace_id else public_url
    target = _apply_workspace(raw_url, workspace_id)
    if not target:
        return _blank('请为实时地址中的 {WorkspaceId} 设置北京业务空间 ID', model, key=key, voice=voice)
    try:
        parts = urlsplit(target)
        host = (parts.hostname or '').lower()
    except ValueError:
        return _blank('实时地址无效', model, key=key, voice=voice)
    if parts.scheme != 'wss' or parts.username is not None or parts.password is not None:
        return _blank('实时地址需要使用不带账号的 wss 地址', model, key=key, voice=voice)
    space = _workspace_label(host)
    legacy = model in LEGACY_MODELS and host in OLD_HOSTS
    if not space and host != 'dashscope.aliyuncs.com' and not legacy:
        return _blank('请使用北京公共网关、北京业务空间地址或与 3.5 模型匹配的旧域名', model, key=key, voice=voice)
    if not key:
        return RealtimeSettings(
            ready=False, reason='未设置课堂专用 API Key 或 DASHSCOPE_API_KEY', model=model, url='', key='',
            voice=voice, workspace_id='', workspace_bound=bool(space), legacy=legacy,
            transcription_model=transcription, ready_timeout=_timeout(cfg.get('QWEN_REALTIME_READY_TIMEOUT')),
        )
    return RealtimeSettings(
        ready=True,
        reason='',
        model=model,
        url=urlunsplit((parts.scheme, parts.netloc, parts.path or REALTIME_PATH, '', '')),
        key=key,
        voice=voice,
        workspace_id=space,
        workspace_bound=bool(space),
        legacy=legacy,
        transcription_model=transcription,
        ready_timeout=_timeout(cfg.get('QWEN_REALTIME_READY_TIMEOUT')),
        tts_url=tts_url, tts_key=tts_key,
    )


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


class DuplexBridge:
    """Stream microphone input and replies with server-side voice activity detection."""

    perception = '你只能听见声音。'

    def __init__(self, browser, settings):
        self.browser = browser
        self.settings = settings
        self.http = None
        self.upstream = None
        self.reader = None
        self.inbox = asyncio.Queue()
        self.update_acks = deque()
        self.lock = asyncio.Lock()
        self.phase = 'closed'
        self.active_response = ''
        self.captions = ReplyCaptions()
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

    async def fail(self, message):
        await self.emit({'type': 'error', 'message': redact(message, self.settings)})

    async def _start(self, data):
        self.check_start(data)
        async with self.lock:
            if self.phase != 'closed':
                raise UserError('通话已经开始')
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
        update = self.session_update(self.settings)
        await self._send(update)
        ack = await self._wait('session.updated', self.settings.ready_timeout)
        self.check_voice_ack(ack, update)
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
        try:
            event = await asyncio.wait_for(self.inbox.get(), timeout)
        except asyncio.TimeoutError as exc:
            self._drain_inbox()
            raise UserError('云端响应超时，本轮已取消') from exc
        if event is None:
            raise UserError('云端连接已断开')
        if event.get('type') == 'error':
            raise UpstreamRejected(public_error(event, self.settings))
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
                    # VAD can cancel a reply before our barge-in cancellation arrives,
                    # including while a separate voice update is awaiting confirmation.
                    error = event.get('error') or {}
                    code = str(error.get('code') or '').lower()
                    message = str(error.get('message') or '').lower()
                    if 'cancel' in code + message and ('no active' in message or 'not_active' in code):
                        continue
                    if self.update_acks and self.update_acks.popleft() == 'context':
                        await self.fail(public_error(event, self.settings))
                        continue
                    if self.phase in {'connecting', 'updating_voice'}:
                        await self.inbox.put(event)
                    else:
                        await self.fail(public_error(event, self.settings))
                elif kind in {'session.created', 'session.updated'}:
                    if kind == 'session.updated' and self.update_acks and self.update_acks.popleft() == 'context':
                        continue
                    if self.phase in {'connecting', 'updating_voice'}:
                        await self.inbox.put(event)
                else:
                    await self._on_stream(event)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if not self._closing:
                log.warning('upstream read failed: %s', redact(str(exc), self.settings)[:300])
        finally:
            if self.phase in {'connecting', 'updating_voice'}:
                await self.inbox.put(None)
            elif not self._closing:
                await self.fail('云端连接已断开')
                await self.close()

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
        async with self.lock:
            self.phase = 'closed'
        _bridges.discard(self)
        await self.inbox.put(None)
        await self._close_upstream()

    def check_start(self, data):
        if data.get('confirm_self') is not True:
            raise UserError('请先确认由讲解员本人使用云端语音。')

    @classmethod
    def configure(cls, settings):
        audio_input = {'type': 'pcm', 'sample_rate': INPUT_RATE}
        if settings.model.startswith('qwen3.8'):
            audio_input.update(sample_format='s16le', channels=1, packing='interleaved', channel_layout='mono')
        return {
            'type': 'session.update',
            'session': {
                'modalities': ['text', 'audio'],
                'voice': settings.voice,
                'instructions': (
                    '你是正在和成年讲解员做早教演示的小猫知学侠。用明亮、温柔的普通话和眼前的人聊天。'
                    '好奇时句尾稍微扬起，猜对时让人听出笑意，安慰时轻一点、慢一点。'
                    '自然停顿，每次一两句就等对方接话。'
                    '儿歌可以轻快地唱，古诗按诗句换气。也可以猜谜和玩成语接龙。'
                    '不要索取个人信息。' + cls.perception + VOICE_STYLE
                ),
                'turn_detection': {'type': 'server_vad', 'threshold': 0.5, 'silence_duration_ms': 650},
                'input_audio_transcription': {'model': settings.transcription_model},
                'audio': {
                    'input': {'format': audio_input},
                    'output': {'voice': settings.voice, 'format': {'type': 'pcm', 'sample_rate': OUTPUT_RATE}},
                },
            },
        }

    def session_update(self, settings):
        return self.configure(settings)

    @staticmethod
    def check_voice_ack(ack, update):
        session = ack.get('session') or {}
        confirmed = session.get('audio', {}).get('output', {}).get('voice') or session.get('voice')
        if confirmed and confirmed != update['session']['audio']['output']['voice']:
            raise UserError('云端未确认所选音色，请重新接通。')

    async def handle(self, data):
        try:
            if not isinstance(data, dict):
                raise UserError('消息格式无效')
            kind = data.get('type')
            if kind == 'session.start':
                await self._start(data)
            elif kind == 'session.end':
                await self.emit({'type': 'session.closed'})
                await self.close()
            elif kind == 'audio.append' and self.phase == 'idle':
                await self._append_audio(data)
            else:
                raise UserError('无效的语音消息，或会话尚未就绪。')
        except UserError as exc:
            await self.fail(str(exc))

    async def _append_audio(self, data):
        decode_pcm(data.get('pcm16_b64'))
        await self._send({'type': 'input_audio_buffer.append', 'audio': data['pcm16_b64']})

    async def _on_stream(self, event):
        kind = event.get('type', '')
        item = event.get('item_id') or ''
        response = event.get('response_id') or (event.get('response') or {}).get('id', '')
        if kind == 'response.created':
            self.active_response = response
        elif kind == 'response.done':
            if self.active_response == response:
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
        self.captions.clean(packet)
        await self.emit(packet)
        if kind == 'input_audio_buffer.speech_started' and self.active_response:
            # The service may already have cancelled generation on VAD. The UI also
            # stops buffered PCM immediately and ignores late chunks for that ID.
            self.active_response = ''
            await self._send({'type': 'response.cancel'})

@dataclass
class LiveTurn:
    item: str
    scene: str
    user_id: str
    speaker: dict = field(default_factory=dict)
    reviewed_text: str = ''
    response: str = ''
    voice: str = ''
    transcript: str = ''
    reply: str = ''
    done: bool = False
    interrupted: bool = False
    blocked: bool = False
    recorded: bool = False
    needs_redub: bool = False
    caption_pending: str = ''
    asr_fallback: object = None
    audio: bytearray = field(default_factory=bytearray)


class VideoDuplexBridge(DuplexBridge):
    perception = '你能听到对方说话，也能看到对方说话时的摄像头画面。结合最新画面自然回答，看不清时请对方调整镜头。'
    voice_block_announce_cooldown = 90.0

    def __init__(self, browser, settings, embodied_service=None):
        super().__init__(browser, settings)
        self.embodied_service = embodied_service
        self.scene = 'companion'
        self.owner_only = None
        self.share_camera = False
        self.identifications = set()
        self.policy_checked_at = float('-inf')
        self.privacy_preflight = False
        self.report_mic_activity = False
        self.reviewed_turns = deque(maxlen=32)
        self.local_audio = bytearray()
        self.local_quiet = 0
        self.local_voice_bytes = 0
        self.local_preroll = deque(maxlen=8)
        self.local_noise_frames = deque(maxlen=40)
        self.local_noise_power = None
        self._last_unclear_notice = float('-inf')
        self.local_discard = False
        self.local_peak_rms = 0.0
        self._local_preview_at = 0
        self._local_turn_epoch = 0
        self._local_activity_at = float('-inf')
        self._last_voice_block_announce = float('-inf')
        self.noise_floor = 0.0
        self.noise_frames = deque(maxlen=50)
        self.echo_gain = 1.15
        self.barge_audio = bytearray()
        self._reset_barge_in()
        self.gate_required = None
        self._reset_gate()
        self.turns = OrderedDict()
        self.voices = video_voices(settings)
        self.mic_enabled = False
        self.received_audio = False
        self.speech_item = ''
        self.cloud_speech_started = asyncio.Event()
        self.pending_image = None
        self.frame_time = self.sent_at = float('-inf')
        self.child_response = ''
        self.child_voice = ''
        self.reply_text = ''
        self.narration = None

    def _reset_gate(self):
        self.gate_state = 'waiting'
        self.held = bytearray()
        self.probe = bytearray()
        self.quiet_bytes = 0

    def session_update(self, settings):
        update = self.configure(settings)
        if self.embodied_service:
            update['session']['instructions'] = self.live_instructions()
        elif not self.share_camera:
            update['session']['instructions'] = update['session']['instructions'].replace(
                self.perception, DuplexBridge.perception)
        return update

    def live_instructions(self):
        camera = '摄像头画面已开启。' if self.share_camera else '当前摄像头已关闭，只能听到声音。'
        # The speaker changes between turns. Never put a biometric profile's
        # private memory in persistent cloud session instructions.
        return self.embodied_service.build_live_instructions(self.scene, speaker={}, allow_private=False) + '\n' + camera

    async def refresh_context(self):
        if self.embodied_service:
            self.update_acks.append('context')
            await self._send({'type': 'session.update', 'session': {'instructions': self.live_instructions()}})

    @classmethod
    def configure(cls, settings):
        if settings.voice not in CHILD_VOICES:
            return super().configure(settings)
        # Omni sees and hears the turn. Its text response goes to the child TTS voice.
        update = super().configure(replace(settings, voice='Tina'))
        update['session']['modalities'] = ['text']
        return update

    async def stop_narration(self):
        task, self.narration = self.narration, None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _interrupt_blocked_playback(self, response, text):
        if self.embodied_service and (block := self.embodied_service.playback_block(text)):
            await self.emit({'type': 'playback.interrupt', 'response_id': response, 'message': block['reply']})
            return True
        return False

    async def narrate(self, response, voice, text):
        done = {'type': 'response.done', 'response_id': response}
        if await self._interrupt_blocked_playback(response, text):
            await self.emit(done)
            return
        try:
            async with asyncio.timeout(30):
                if voice in CHILD_VOICES:
                    pcm = await child_audio(self.http, self.settings, voice, text)
                else:
                    pcm = await _omni_pcm(self.http, replace(self.settings, voice=voice), text)
            for offset in range(0, len(pcm), 32_000):
                if await self._interrupt_blocked_playback(response, text):
                    break
                await self.emit({'type': 'response.audio.delta', 'response_id': response,
                                 'delta': base64.b64encode(pcm[offset:offset + 32_000]).decode('ascii')})
        except (aiohttp.ClientError, ValueError, RuntimeError, TimeoutError, UserError):
            await self.emit({'type': 'voice.notice', 'message': '配音暂时未能播放，回复已显示在字幕中。'})
        await self.emit(done)

    async def close(self):
        self.pending_image = None
        for task in self.identifications:
            task.cancel()
        await asyncio.gather(*self.identifications, return_exceptions=True)
        for turn in self.turns.values():
            if turn.asr_fallback:
                turn.asr_fallback.cancel()
                turn.asr_fallback = None
        self._reset_gate()
        self._reset_local_audio()
        self._reset_barge_in()
        self.reviewed_turns.clear()
        self.turns.clear()
        await self.stop_narration()
        await super().close()

    def check_start(self, data):
        super().check_start(data)
        if self.embodied_service:
            guard = self.embodied_service.policy_block(active=True)
            if guard:
                raise UserError(guard['reply'])
        if not isinstance(data.get('share_camera'), bool):
            raise UserError('请选择是否共享摄像头画面。')
        if self.phase == 'closed':
            self.share_camera = data['share_camera']
            self.scene = self.check_scene(data.get('scene', 'companion'))
            if not isinstance(data.get('privacy_preflight', False), bool):
                raise UserError('本地隐私预审状态无效')
            self.privacy_preflight = bool(self.embodied_service and data.get('privacy_preflight'))
            self.report_mic_activity = data.get('report_mic_activity') is True
            if 'owner_only' in data:
                if not isinstance(data['owner_only'], bool):
                    raise UserError('只听主人状态无效')
                self.owner_only = data['owner_only']
            voice = data.get('voice', self.embodied_service.active_voice if self.embodied_service else self.settings.voice)
            self.settings = self.with_voice(voice)

    async def _start(self, data):
        await super()._start(data)
        if self.embodied_service:
            self.embodied_service.active_voice = self.settings.voice

    @staticmethod
    def check_scene(scene):
        if scene not in ('companion', 'study'):
            raise UserError('场景必须是 companion 或 study。')
        return scene

    def with_voice(self, voice):
        if isinstance(voice, str) and voice in CHILD_VOICES and self.settings.ready and not self.settings.tts_url:
            raise UserError('童声需要在大模型设置中配置配音专用或通用 API Key。')
        if not isinstance(voice, str) or voice not in self.voices:
            raise UserError('当前模型不支持这个声音角色。')
        return replace(self.settings, voice=voice)

    async def change_voice(self, voice):
        try:
            settings = self.with_voice(voice)
        except UserError as exc:
            await self.emit({'type': 'voice.rejected', 'voice': self.settings.voice, 'message': str(exc)})
            return
        if voice != self.settings.voice:
            self.phase = 'updating_voice'
            try:
                update = self.session_update(settings)
                self.update_acks.append('voice')
                await self._send(update)
                ack = await self._wait('session.updated', self.settings.ready_timeout)
                self.check_voice_ack(ack, update)
                self.settings = settings
            except UpstreamRejected as exc:
                await self.emit({'type': 'voice.rejected', 'voice': self.settings.voice, 'message': str(exc)})
                return
            except UserError as exc:
                await self.fail(str(exc))
                await self.close()
                return
            finally:
                if not self._closing:
                    self.phase = 'idle'
        if self.embodied_service:
            self.embodied_service.active_voice = voice
        await self.emit({'type': 'voice.changed', 'voice': voice})

    async def set_microphone(self, enabled):
        if not isinstance(enabled, bool):
            raise UserError('麦克风状态无效')
        self.mic_enabled = enabled
        if enabled:
            self.noise_floor = 0.0
            self.noise_frames.clear()
            self.local_noise_frames.clear()
        if not enabled:
            self._reset_barge_in()
            if self.privacy_preflight:
                await self._finish_local_audio()
                self._reset_local_audio()
                return
            self.pending_image = None
            await self._finish_probe()
            self._reset_gate()
            if self.received_audio:
                # Let VAD finish speech even when the mic stops mid-word.
                silence = base64.b64encode(bytes(INPUT_RATE * 2)).decode('ascii')
                await self._send({'type': 'input_audio_buffer.append', 'audio': silence})
            self.received_audio = False

    async def handle(self, data):
        kind = data.get('type') if isinstance(data, dict) else None
        if kind not in ('image.append', 'audio.append', 'microphone.set', 'session.voice',
                        'session.scene', 'session.owner_only', 'session.refresh_context', 'camera.set'):
            return await super().handle(data)
        try:
            if self.phase != 'idle':
                raise UserError('视频通话尚未接通。')
            if kind == 'microphone.set':
                await self.set_microphone(data.get('enabled'))
            elif kind == 'session.voice':
                await self.change_voice(data.get('voice'))
            elif kind == 'session.scene':
                scene = self.check_scene(data.get('scene'))
                if scene != self.scene:
                    self._reset_gate()
                    self._reset_local_audio()
                    self._reset_barge_in()
                    self.pending_image = None
                    await self._send({'type': 'input_audio_buffer.clear'})
                    self.scene = scene
                await self.refresh_context()
                await self.emit({'type': 'session.scene', 'scene': scene})
            elif kind == 'session.owner_only':
                if not isinstance(data.get('enabled'), bool):
                    raise UserError('只听主人状态无效')
                enabled = data['enabled']
                if enabled != self.owner_only:
                    self._reset_gate()
                    self._reset_local_audio()
                    self._reset_barge_in()
                    self.pending_image = None
                    await self._send({'type': 'input_audio_buffer.clear'})
                    self.owner_only = enabled
                await self.emit({'type': 'session.owner_only', 'enabled': self.owner_only})
            elif kind == 'session.refresh_context':
                await self.refresh_context()
            elif kind == 'camera.set':
                if not isinstance(data.get('enabled'), bool):
                    raise UserError('摄像头状态无效')
                self.share_camera = data['enabled']
                self.pending_image = None
                await self.refresh_context()
                await self.emit({'type': 'camera.changed', 'enabled': self.share_camera})
            elif self.mic_enabled:
                now = asyncio.get_running_loop().time()
                if self.embodied_service and now - self.policy_checked_at >= 1:
                    self.policy_checked_at = now
                    guard = self.embodied_service.policy_block(active=True)
                    if guard:
                        await self.set_microphone(False)
                        await self.emit({'type': 'voice.notice', 'message': guard['reply']})
                        return
                if kind == 'audio.append':
                    await self._append_audio(data)
                elif self.share_camera:
                    decode_jpeg(data.get('jpeg_b64'))
                    self.pending_image = data['jpeg_b64']
                    self.frame_time = asyncio.get_running_loop().time()
        except UserError as exc:
            await self.fail(str(exc))

    async def _on_stream(self, event):
        kind = event.get('type') or ''
        response = event.get('response_id') or (event.get('response') or {}).get('id', '')
        if self.embodied_service and await self._on_live_event(event, kind, response):
            return
        if kind == 'input_audio_buffer.speech_started':
            await self.stop_narration()
            self.child_response = self.reply_text = ''
            self.speech_item = event.get('item_id') or ''
            self.cloud_speech_started.set()
        elif kind == 'input_audio_buffer.speech_stopped':
            self.speech_item = ''
            self.cloud_speech_started.clear()
        elif kind == 'response.created':
            await self.stop_narration()
            self.child_voice = self.settings.voice
            self.child_response = response if self.child_voice in CHILD_VOICES else ''
            self.reply_text = ''
        elif response and response == self.child_response:
            if kind == 'response.text.delta':
                self.reply_text += event.get('delta', '')
            elif kind == 'response.text.done':
                self.reply_text = event.get('text') or self.reply_text
            elif kind == 'response.audio.delta':
                return
            elif kind == 'response.done':
                self.child_response = ''
                text = spoken_text(self.reply_text).strip()
                if text and (event.get('response') or {}).get('status', 'completed') == 'completed':
                    self.active_response = ''
                    self.captions.clean(event)
                    self.narration = asyncio.create_task(self.narrate(response, self.child_voice, text))
                    return
        await super()._on_stream(event)

    def _turn(self, item):
        if item and item not in self.turns and '' in self.turns and not self.turns[''].transcript:
            # Some peers send response.created before the corresponding ASR item ID.
            pending = self.turns.pop('')
            pending.item = item
            self.turns[item] = pending
        if item not in self.turns:
            if self.reviewed_turns:
                speaker, text, scene, uid = self.reviewed_turns.popleft()
            else:
                speaker, text, scene, uid = {}, '', self.scene, self.embodied_service.active_user_id
            self.turns[item] = LiveTurn(item, scene, uid, speaker=speaker, reviewed_text=text)
            if len(self.turns) > 32:
                self.turns.popitem(last=False)
        return self.turns[item]

    async def _complete_live(self, turn):
        # ASR completion and response.done are independently delivered by Omni.
        if turn.recorded or not turn.done or not turn.transcript:
            return
        if turn.asr_fallback and turn.asr_fallback is not asyncio.current_task():
            turn.asr_fallback.cancel()
        turn.asr_fallback = None
        turn.recorded = True
        reply = spoken_text(turn.reply).strip()
        if not turn.blocked and reply:
            update = self.embodied_service.record_live_turn(turn.transcript, reply, scene=turn.scene,
                                                            user_id=turn.user_id, speaker=turn.speaker)
            await self.emit({'type': 'embodied.update', 'item_id': turn.item, 'response_id': turn.response, **update})
            if update.get('blocked'):
                turn.audio.clear()
                await self.emit({'type': 'response.done', 'response_id': turn.response})
                await self._refusal(update['reply'])
                return
            reviewed = update.get('reply', reply)
            turn.needs_redub |= reviewed != reply
            reply = reviewed
            await self.refresh_context()
            if not turn.interrupted and not await self._interrupt_blocked_playback(turn.response, reply):
                if reply:
                    await self.emit({'type': turn.caption_pending or 'response.text.done', 'response_id': turn.response,
                                     'text': reply, 'transcript': reply})
                if turn.voice in CHILD_VOICES or turn.needs_redub:
                    await self.stop_narration()
                    if not turn.interrupted:
                        self.narration = asyncio.create_task(self.narrate(turn.response, turn.voice, reply))
                        turn.audio.clear()
                        return
                    turn.audio.clear()
                for start in range(0, len(turn.audio), 32_000):
                    if turn.interrupted or await self._interrupt_blocked_playback(turn.response, reply):
                        break
                    chunk = turn.audio[start:start + 32_000]
                    await self.emit({'type': 'response.audio.delta', 'response_id': turn.response,
                                     'delta': base64.b64encode(chunk).decode('ascii')})
        turn.audio.clear()
        await self.emit({'type': 'response.done', 'response_id': turn.response})

    async def _asr_timeout(self, turn):
        try:
            await asyncio.sleep(2.5)
            if self._closing or turn.recorded or turn.transcript:
                return
            if turn.reviewed_text:
                await self._live_transcript(
                    {'type': 'conversation.item.input_audio_transcription.completed',
                     'item_id': turn.item, 'transcript': turn.reviewed_text},
                    turn.item,
                )
            else:
                turn.blocked = True
                turn.transcript = '[未听清]'
                await self.emit({'type': 'voice.notice', 'message': '这一句没有听清，请再说一次。'})
                await self._complete_live(turn)
        except asyncio.CancelledError:
            return

    async def _on_live_event(self, event, kind, response):
        item = event.get('item_id') or self.speech_item
        if kind == 'input_audio_buffer.speech_started':
            for previous in self.turns.values():
                previous.interrupted = True
                previous.audio.clear()
            self._turn(item)
        elif kind == 'input_audio_buffer.committed':
            self._turn(item)
        elif kind == 'conversation.item.input_audio_transcription.delta':
            self._turn(item)
            return True
        elif kind in ('conversation.item.input_audio_transcription.completed',
                      'conversation.item.input_audio_transcription.failed'):
            await self._live_transcript(event, item)
            return True
        elif kind.startswith('response.'):
            if response:
                await self._live_response(event, kind, response)
            return True
        return False

    async def _live_transcript(self, event, item):
        if not item:
            item = next((t.item for t in reversed(self.turns.values())
                         if not t.transcript and not t.recorded), '')
        turn = self._turn(item)
        if turn.asr_fallback and turn.asr_fallback is not asyncio.current_task():
            turn.asr_fallback.cancel()
        turn.asr_fallback = None
        text = (turn.reviewed_text or event.get('transcript') or event.get('text') or '').strip()
        if turn.transcript:
            return
        if not text:
            turn.blocked = True
            turn.transcript = '[未听清]'
            if turn.response and self.active_response == turn.response:
                await self._send({'type': 'response.cancel'})
            await self.emit({'type': 'voice.notice', 'message': '这一句没有听清，请再说一次。'})
            await self._complete_live(turn)
            return
        update = await asyncio.to_thread(self.embodied_service.dispatch_live_user_intent, text,
                                         scene=turn.scene, user_id=turn.user_id, speaker=turn.speaker)
        turn.user_id = update['active_user']['user_id']
        turn.blocked = update['blocked']
        turn.transcript = '[已拦截]' if turn.blocked else text
        if not turn.blocked:
            await super()._on_stream({**event, 'type': 'conversation.item.input_audio_transcription.completed',
                                      'transcript': text})
        await self.emit({'type': 'embodied.update', 'item_id': item, **update})
        if turn.blocked:
            if turn.response and self.active_response == turn.response:
                await self._send({'type': 'response.cancel'})
            await self._refusal(update['reply'])
        elif update['action_notice']:
            await self.refresh_context()
        await self._complete_live(turn)

    async def _live_response(self, event, kind, response):
        turn = next((t for t in self.turns.values() if t.response == response), None)
        if turn is None:
            turn = next((t for t in reversed(self.turns.values())
                         if not t.response and not t.interrupted and not t.recorded), None)
            if turn is None:
                turn = next((t for t in reversed(self.turns.values())
                             if not t.response and not t.recorded), None)
            if turn is None:
                turn = self._turn('')
            turn.response, turn.voice = response, self.settings.voice
        if kind == 'response.created':
            self.active_response = response
            if turn.blocked:
                await self._send({'type': 'response.cancel'})
            else:
                await self.stop_narration()
                await super()._on_stream(event)
            return
        if kind == 'response.done':
            if self.active_response == response:
                self.active_response = ''
            self.captions.clean(event)
            result = event.get('response') or {}
            if result.get('status', 'completed') != 'completed':
                turn.recorded = True
                turn.audio.clear()
                await super()._on_stream(event)
                return
            final = ''.join(part.get('transcript') or part.get('text') or ''
                            for message in result.get('output', []) for part in message.get('content', []))
            if final and turn.reply and final != turn.reply:
                turn.needs_redub = True
            turn.reply = final or turn.reply
            turn.needs_redub |= '喵' in turn.reply
            turn.done = True
            await self._complete_live(turn)
            if not turn.recorded and not turn.transcript and turn.asr_fallback is None:
                turn.asr_fallback = asyncio.create_task(self._asr_timeout(turn))
            return
        if turn.blocked or turn.recorded or turn.interrupted:
            return
        if kind == 'response.audio.delta':
            if not turn.interrupted and turn.voice not in CHILD_VOICES:
                turn.audio.extend(base64.b64decode(event['delta'], validate=True))
                if len(turn.audio) > OUTPUT_RATE * 2 * 120:
                    turn.audio.clear()
                    turn.interrupted = True
            return
        if kind in ('response.text.delta', 'response.audio_transcript.delta'):
            turn.reply += event.get('delta', '')
        elif kind in ('response.text.done', 'response.audio_transcript.done'):
            complete = event.get('transcript') or event.get('text') or turn.reply
            if turn.reply and complete != turn.reply:
                turn.needs_redub = True
            turn.reply = complete
        turn.needs_redub |= '喵' in turn.reply
        # Hold captions with audio until the complete utterance passes review.
        if kind.startswith('response.text'):
            turn.caption_pending = 'response.text.done'
        elif kind.startswith('response.audio_transcript'):
            turn.caption_pending = 'response.audio_transcript.done'

    def owner_gate_enabled(self):
        enforce = (self.scene == 'study') if self.owner_only is None else self.owner_only
        return enforce and bool(self.embodied_service.voiceprint.list_speakers())

    async def _identify(self, pcm, scene, owner_only):
        result = await asyncio.to_thread(self.embodied_service.verify_live_audio, pcm,
                                         scene=scene, owner_only=owner_only, sample_rate=INPUT_RATE)
        if self.scene == scene and self.owner_only == owner_only and not self._closing:
            await self.emit({'type': 'voiceprint.identified', 'speaker': result})

    async def _refusal(self, reply):
        await self._local_reply(reply)

    async def _local_reply(self, reply, transcript='', response_id=None):
        await self.stop_narration()
        for turn in self.turns.values():
            turn.interrupted = True
            turn.audio.clear()
        response = response_id or ('local_' + uuid.uuid4().hex)
        # Use the normal playback lifecycle even though the rejected audio never
        # created a cloud VAD item. No microphone transcript is fabricated.
        await self.emit({'type': 'input_audio_buffer.speech_started', 'item_id': response})
        await self.emit({'type': 'input_audio_buffer.speech_stopped', 'item_id': response})
        if transcript:
            await self.emit({'type': 'conversation.item.input_audio_transcription.completed',
                             'item_id': response, 'transcript': transcript})
        await self.emit({'type': 'response.created', 'response_id': response})
        await self.emit({'type': 'response.text.done', 'response_id': response, 'text': reply})
        self.narration = asyncio.create_task(self.narrate(response, self.settings.voice, reply))

    def _reset_local_audio(self):
        self.local_audio.clear()
        self.local_preroll.clear()
        self.local_noise_power = None
        self.local_quiet = 0
        self.local_voice_bytes = 0
        self.local_discard = False
        self.local_peak_rms = 0.0
        self._local_preview_at = 0
        self._local_turn_epoch += 1

    def _clear_barge_candidate(self):
        self.barge_audio.clear()
        self.barge_run = self.barge_gap = self.barge_retry_at = 0

    def _reset_barge_in(self):
        self._clear_barge_candidate()
        self.barge_latched = False
        self.echo_floor = self.echo_ref = self.echo_tail = 0

    @staticmethod
    def _centered_rms(samples):
        if not samples.size:
            return 0.0
        centered = samples - float(np.mean(samples))
        return float(np.sqrt(np.mean(centered * centered)))

    @staticmethod
    def _frame_power(samples):
        return np.abs(np.fft.rfft((samples - samples.mean()) * VOICE_WINDOW)) ** 2

    @classmethod
    def _speech_spectrum(cls, samples):
        # A broad, flat spectrum is typical of air noise and sharp impacts.
        # Use it alongside the adaptive floor and keep short gaps within speech.
        if samples.size != VOICE_FRAME_SAMPLES:
            return False
        return cls._speech_band(cls._frame_power(samples))

    @staticmethod
    def _speech_band(power):
        power = np.maximum(power[2:80], 1e-9)
        return float(np.exp(np.log(power).mean()) / power.mean()) < 0.40

    def _begin_local_turn(self, *, preroll=True):
        if len(self.local_noise_frames) >= MIN_NOISE_FRAMES:
            noise_power = np.median(self.local_noise_frames, axis=0) / np.log(2.0)
            if np.any(noise_power):
                self.local_noise_power = noise_power
        if preroll:
            self.local_audio.extend(b''.join(self.local_preroll))
        self.local_preroll.clear()

    async def _interrupt_playback(self):
        response, self.active_response = self.active_response, ''
        self.child_response = self.reply_text = ''
        for turn in self.turns.values():
            turn.interrupted = True
            turn.audio.clear()
        # Tell the speaker to stop before waiting on any cloud round trip.
        await self.emit({'type': 'playback.interrupt', 'response_id': response})
        await self.stop_narration()
        if response:
            await self._send({'type': 'response.cancel'})

    async def _filter_playback_audio(self, pcm, data):
        browser_playing = data.get('playback_active') is True
        robot = data.get('robot_mic') is True
        playing = browser_playing or bool(self.active_response or (self.narration and not self.narration.done()))
        if not playing and (not robot or not self.echo_tail):
            # With browser AEC, keep a short onset even if playback ends just
            # before it reaches the interrupt threshold — unless that candidate
            # already failed owner verification (bystander speech).
            onset = bytes(self.barge_audio) if (not robot and not self.barge_retry_at) else b''
            self._reset_barge_in()
            return onset + pcm

        window = VOICE_FRAME_BYTES
        reference = data.get('ref_rms')
        reference = reference * 32768 if type(reference) in (int, float) and 0 <= reference <= 1 else 0
        if robot and browser_playing:
            self.echo_tail = window * 8  # The last PCM block can straddle speaker shutdown.
        robot_echo = robot and (browser_playing or self.echo_tail > 0)
        has_owner = bool(self.embodied_service and any(
            speaker.get('is_owner') for speaker in self.embodied_service.voiceprint.list_speakers()
        ))
        # In owner-only mode, laptop barge-in must ALSO verify the owner's voiceprint
        # so nearby bystanders talking can never cancel AI's reply.
        require_owner = has_owner and (robot_echo or self.owner_gate_enabled())
        outgoing = bytearray()
        for start in range(0, len(pcm), window):
            frame = pcm[start:start + window]
            if robot_echo and not browser_playing:
                self.echo_tail = max(0, self.echo_tail - len(frame))
            if not playing and not self.echo_tail:
                self._reset_barge_in()
                outgoing.extend(pcm[start:])
                break
            if self.barge_latched and not robot_echo:
                outgoing.extend(pcm[start:])
                break
            samples = np.frombuffer(frame, dtype='<i2').astype(np.float32)
            rms = self._centered_rms(samples)
            if robot_echo:
                # Conditioned PDM and speaker PCM use different gains. Follow
                # the measured room envelope and learn their coupling only
                # from frames below the double-talk threshold.
                self.echo_ref = max(reference, self.echo_ref * .85)
                if not self.echo_floor and not require_owner:
                    self.echo_floor = min(rms, reference * 4) if reference > 100 else rms
                expected = max(self.echo_floor, self.echo_ref * self.echo_gain)
                threshold = max(350 if require_owner else 500, expected * (1.55 if require_owner else 2.8))
                if self.barge_latched:
                    outgoing.extend(frame if rms > max(180, expected * 1.25) else bytes(len(frame)))
                    continue
                if rms < threshold and browser_playing:
                    self.echo_floor += (rms - self.echo_floor) * (.32 if rms > self.echo_floor else .055)
                    if reference > 100 and rms >= 105:
                        ratio = min(8., rms / reference)
                        self.echo_gain = max(.2, self.echo_gain + (ratio - self.echo_gain)
                                             * (.21 if ratio > self.echo_gain else .016))
            else:
                threshold = max(260 if require_owner else 170, self.noise_floor * (3.0 if require_owner else 2.5))
            if rms < threshold or (self.privacy_preflight and not self._speech_spectrum(samples)):
                # A short syllable boundary is not the end of double talk.
                # Keep its timing but never add an echo-only frame.
                self.barge_gap += len(frame)
                if (robot_echo or require_owner) and self.barge_run and self.barge_gap <= window * 2:
                    self.barge_audio.extend(bytes(len(frame)))
                    continue
                self._clear_barge_candidate()
                continue
            self.barge_gap = 0
            self.barge_audio.extend(frame)
            self.barge_run += len(frame)
            if len(self.barge_audio) > window * 40:
                del self.barge_audio[:-window * 40]  # Bound long, unmatched candidates.
            min_frames = 18 if robot_echo else (16 if require_owner else 8)
            if self.barge_run < max(window * min_frames, self.barge_retry_at):
                continue
            if require_owner:
                result = await asyncio.to_thread(
                    self.embodied_service.verify_live_audio,
                    bytes(self.barge_audio[-window * 28:]),
                    scene=self.scene, owner_only=True, sample_rate=INPUT_RATE,
                )
                if not result.get('recognized') or not result.get('is_owner') or not result.get('allowed'):
                    self.barge_retry_at = self.barge_run + window * 8
                    continue
            self.barge_latched = True
            if self.privacy_preflight:
                if not self.local_discard:
                    if not self.local_audio:
                        self._begin_local_turn(preroll=False)
                    self.local_audio.extend(self.barge_audio)
                    self.local_quiet = 0
                    self.local_voice_bytes += self.barge_run
            else:
                outgoing.extend(self.barge_audio)
            self._clear_barge_candidate()
            await self._interrupt_playback()
        return bytes(outgoing)

    async def _precheck_local_speaker(self, pcm, scene, owner_only, noise_power, epoch):
        pcm = await asyncio.to_thread(_denoise_live_pcm, pcm, noise_power)
        result = await asyncio.to_thread(self.embodied_service.verify_live_audio, pcm,
                                         scene=scene, owner_only=owner_only, sample_rate=INPUT_RATE)
        if self.scene == scene and self.owner_only == owner_only and not self._closing and epoch == self._local_turn_epoch:
            if self.report_mic_activity and self.owner_gate_enabled():
                matched = bool(result.get('recognized') and result.get('is_owner') and result.get('allowed'))
                await self.emit({'type': 'microphone.owner', 'matched': matched})
            if result.get('recognized'):
                await self.emit({'type': 'voiceprint.identified', 'speaker': result, 'preview': True})

    def _consume_block_announcement(self):
        now = asyncio.get_running_loop().time()
        announce = (now - self._last_voice_block_announce) >= self.voice_block_announce_cooldown
        if announce:
            self._last_voice_block_announce = now
        return announce

    def _local_voiced(self, samples):
        # 105 stays the quiet-room baseline. Remove per-frame DC offset first so
        # ESP32 PDM bias never traps VAD in "voiced" mode, and adapt across all
        # span ranges (no dead-zone between 1.25 and 1.8 on laptop room noise).
        rms = self._centered_rms(samples)
        power = self._frame_power(samples) if samples.size == VOICE_FRAME_SAMPLES and rms >= 105 else None
        speech_shaped = power is not None and self._speech_band(power)
        if not self.local_audio or not speech_shaped:
            self.noise_frames.append(rms)
        if not self.local_audio and not speech_shaped and samples.size == VOICE_FRAME_SAMPLES:
            if power is not None:
                self.local_noise_frames.append(power)
            elif self.local_noise_frames:
                # Quiet frames age out a previous room-noise estimate.
                self.local_noise_frames.append(np.zeros_like(self.local_noise_frames[-1]))
        floor = self.noise_floor
        if rms < floor:
            floor += (rms - floor) * 0.55
        if len(self.noise_frames) >= 20:
            low, high = np.percentile(np.fromiter(self.noise_frames, dtype=np.float64), (20, 80))
            low = float(low)
            span = float(high) / max(low, 1.0)
            if span < 1.8:
                floor += (low - floor) * (0.35 if low < 1400.0 else 0.001)
            else:
                floor += (low - floor) * (0.4 if low < floor else 0.16)
        self.noise_floor = max(0.0, floor)
        noise_ready = len(self.local_noise_frames) >= MIN_NOISE_FRAMES
        threshold = max(105.0, self.noise_floor * (1.30 if noise_ready else 2.5))
        if self.local_audio and self.local_peak_rms > 400.0:
            threshold = max(threshold, min(260.0, self.local_peak_rms * 0.14))
        voiced = rms >= threshold and speech_shaped
        if voiced:
            self.local_peak_rms = max(self.local_peak_rms, rms)
        return voiced

    async def _append_local_audio(self, pcm):
        # Hold each complete clip here. Cloud VAD receives reviewed public
        # turns only, so these can still include video/camera input.
        window = VOICE_FRAME_BYTES
        owner_meter = self.report_mic_activity and self.owner_gate_enabled()
        for start in range(0, len(pcm), window):
            frame = pcm[start:start + window]
            samples = np.frombuffer(frame, dtype='<i2').astype(np.float32)
            voiced = self._local_voiced(samples)
            if not self.local_audio and not self.local_discard:
                if not voiced:
                    self.local_preroll.append(frame)
                    continue
                self._begin_local_turn()
            self.local_quiet = 0 if voiced else self.local_quiet + len(frame)
            if not self.local_discard and (voiced or self.local_audio):
                self.local_audio.extend(frame)
                if voiced:
                    self.local_voice_bytes += len(frame)
                    if self.report_mic_activity and self.local_voice_bytes >= MIN_LOCAL_VOICE_BYTES:
                        now = asyncio.get_running_loop().time()
                        if now - self._local_activity_at >= .75:
                            self._local_activity_at = now
                            await self.emit({'type': 'microphone.activity'})
            repeat_meter = owner_meter and len(self.local_audio) - self._local_preview_at >= INPUT_RATE * 2 * .72
            if (not self.local_discard and self.local_voice_bytes >= int(INPUT_RATE * 2 * .55)
                    and (not self._local_preview_at or (voiced and repeat_meter))):
                self._local_preview_at = len(self.local_audio)
                task = asyncio.create_task(
                    self._precheck_local_speaker(bytes(self.local_audio[-INPUT_RATE * 2:]), self.scene,
                                                 self.owner_only, self.local_noise_power, self._local_turn_epoch)
                )
                self.identifications.add(task)
                task.add_done_callback(self.identifications.discard)
            if len(self.local_audio) > INPUT_RATE * 2 * 8:
                self.local_audio.clear()
                self.local_discard = True
                await self.emit({'type': 'voice.notice', 'message': '这一句有点长，请分成几句再说。'})
            endpoint = .60 if self.local_noise_power is not None and self.noise_floor >= 400 else .42
            if self.local_quiet >= INPUT_RATE * 2 * endpoint:
                await self._finish_local_audio()
                self._reset_local_audio()

    async def _finish_local_audio(self):
        if not self.local_audio:
            return
        tail = max(0, self.local_quiet - INPUT_RATE * 2 // 10)
        raw = bytes(self.local_audio[:len(self.local_audio) - tail])
        self.local_audio.clear()
        if self.local_voice_bytes < MIN_LOCAL_VOICE_BYTES:
            self.pending_image = None
            return
        service, scene = self.embodied_service, self.scene
        pcm = await asyncio.to_thread(_denoise_live_pcm, raw, self.local_noise_power)
        isolated = await asyncio.to_thread(service.separate_owner_audio, raw) if self.owner_gate_enabled() else None
        if isolated is not None:
            pcm, speaker = isolated
        else:
            speaker = await asyncio.to_thread(service.verify_live_audio, pcm, scene=scene,
                                              owner_only=self.owner_only, sample_rate=INPUT_RATE, check_segments=True)
        if (isolated is None and pcm is not raw and speaker.get('allowed') is False and not speaker.get('recognized')
                and speaker.get('reason') in {'non_owner_in_study_mode', 'insufficient_speech'}):
            original = await asyncio.to_thread(service.verify_live_audio, raw, scene=scene,
                                               owner_only=self.owner_only, sample_rate=INPUT_RATE, check_segments=True)
            if original.get('allowed'):
                speaker = original
        if speaker.get('allowed') is False and self.owner_gate_enabled():
            self.pending_image = None
            service.mcp.record_voice_block()
            reply = speaker['reply']
            await self.emit({'type': 'voiceprint.blocked', 'speaker': speaker, 'reply': reply,
                             'silent': True, 'face_id': 7, 'traces': service._chat_traces('guest')})
            return
        try:
            text = await asyncio.to_thread(service.recognize_live_audio, pcm)
            if not text and isolated is None and pcm is not raw:
                text = await asyncio.to_thread(service.recognize_live_audio, raw)
                if text:
                    pcm = raw
        except ValueError:
            self.pending_image = None
            await self.emit({'type': 'voice.notice', 'message': '本地语音暂时无法转录，请试试文字对话。'})
            return
        if self._closing:
            return
        if not text:
            now = asyncio.get_running_loop().time()
            if now - self._last_unclear_notice >= 2.0:
                self._last_unclear_notice = now
                await self.emit({'type': 'voice.notice', 'message': '刚才没听清，请再说一遍。'})
            return
        await self.emit({'type': 'voiceprint.identified', 'speaker': speaker})
        uid, _, role = service._chat_identity(speaker=speaker)
        identity_question = safety.identity_inquiry(text)
        if not identity_question and (service.policy_block(text) or safety.safety_redirect(text, trusted=role != 'guest')):
            self.pending_image = None
            update = await asyncio.to_thread(service.dispatch_live_user_intent, text, scene=scene, speaker=speaker)
            if update['blocked']:
                await self.emit({'type': 'embodied.update', **update})
                await self._refusal(update['reply'])
            return
        if identity_question or safety.private_inquiry(text) or facts.answer(text):
            self.pending_image = None
            # Personal and deterministically verified questions use the scoped agent without forwarding microphone audio.
            task = asyncio.create_task(self._answer_local_turn(text, scene, speaker))
            self.identifications.add(task)
            task.add_done_callback(self.identifications.discard)
            return
        if service.agent.is_direct_control(text):
            update = await asyncio.to_thread(service.dispatch_live_user_intent, text, scene=scene, speaker=speaker)
            if update.get('blocked'):
                self.pending_image = None
                await self.emit({'type': 'embodied.update', **update})
                await self._refusal(update['reply'])
                return
            if update.get('tool_calls') and update.get('action_notice'):
                self.pending_image = None
                response_id = 'local_' + uuid.uuid4().hex
                await self._local_reply(update['action_notice'], text, response_id=response_id)
                await self.emit({'type': 'embodied.update', 'item_id': response_id, **update})
                await self.refresh_context()
                return
        self.reviewed_turns.append((speaker, text, scene, uid))
        now = asyncio.get_running_loop().time()
        onset = 0
        if self.share_camera and self.pending_image and now - self.frame_time < 5.0:
            # Cloud VAD must open the turn before it will associate the frame with this speech.
            frame, self.pending_image = self.pending_image, None
            onset = min(INPUT_RATE, len(pcm) // 4 * 2)
            await self._forward_audio(pcm[:onset])
            try:
                await asyncio.wait_for(self.cloud_speech_started.wait(), timeout=1.5)
            except TimeoutError:
                pass  # Resume the audio promptly if the short onset did not trigger VAD.
            self.sent_at = asyncio.get_running_loop().time()
            await self._send({'type': 'input_image_buffer.append', 'image': frame})
        for start in range(onset, len(pcm), MAX_PCM_MESSAGE):
            await self._forward_audio(pcm[start:start + MAX_PCM_MESSAGE])
        await self._forward_audio(bytes(INPUT_RATE * 2))

    async def _answer_local_turn(self, text, scene, speaker):
        result = await self.embodied_service._chat(text, scene, speaker=speaker)
        response_id = 'local_' + uuid.uuid4().hex
        if result['blocked']:
            await self.emit({'type': 'embodied.update', 'item_id': response_id, **result})
            await self._local_reply(result['reply'], response_id=response_id)
            return
        await self._local_reply(result['reply'], text, response_id=response_id)
        await self.emit({'type': 'embodied.update', 'item_id': response_id, **result})

    async def _finish_probe(self):
        if not self.probe:
            return
        pcm = bytes(self.probe)
        self.probe.clear()
        if not self.owner_gate_enabled():
            task = asyncio.create_task(self._identify(pcm, self.scene, self.owner_only))
            self.identifications.add(task)
            task.add_done_callback(self.identifications.discard)
            self.gate_state = 'open'
            if self.held:
                await self._forward_audio(self.held)
                self.held.clear()
            return
        gate = await asyncio.to_thread(self.embodied_service.verify_live_audio, pcm,
                                       scene=self.scene, owner_only=self.owner_only, sample_rate=INPUT_RATE)
        if gate.get('allowed'):
            self.gate_state = 'open'
            await self.emit({'type': 'voiceprint.identified', 'speaker': gate})
            await self._forward_audio(self.held)
        else:
            self.gate_state = 'blocked'
            self.pending_image = None
            self.received_audio = False
            await self._send({'type': 'input_audio_buffer.clear'})
            if self.active_response:
                await self._send({'type': 'response.cancel'})
            self.embodied_service.mcp.record_voice_block()
            reply = gate.get('reply') or '专注学习模式已开启，我现在只听主人说话哦！'
            await self.emit({'type': 'voiceprint.blocked', 'speaker': {**gate, 'allowed': False},
                             'reply': reply, 'silent': True, 'face_id': 7,
                             'traces': self.embodied_service.mcp.traces(limit=25)})
        self.held.clear()

    async def _append_audio(self, data):
        pcm = decode_pcm(data.get('pcm16_b64'))
        pcm = await self._filter_playback_audio(pcm, data)
        if not pcm:
            return
        service = self.embodied_service
        if not service:
            return await self._forward_audio(pcm)
        if self.privacy_preflight:
            return await self._append_local_audio(pcm)
        gated = self.owner_gate_enabled()
        if self.gate_required != gated:
            self._reset_gate()
            self.gate_required = gated
        if not gated:
            await self._forward_audio(pcm)
        # Examine 20 ms windows even when a client batches several turns in a packet.
        window = INPUT_RATE * 2 // 50
        outgoing = bytearray()
        for start in range(0, len(pcm), window):
            frame = pcm[start:start + window]
            samples = np.frombuffer(frame, dtype='<i2').astype(np.float32)
            centered = samples - float(np.mean(samples)) if samples.size else samples
            voiced = bool(centered.size and np.mean(centered * centered) >= 105 ** 2)
            self.quiet_bytes = 0 if voiced else self.quiet_bytes + len(frame)
            if self.gate_state == 'waiting' and voiced:
                self.probe.extend(frame)
            if gated:
                if self.gate_state == 'open':
                    outgoing.extend(frame)
                elif self.gate_state == 'waiting' and self.probe:
                    self.held.extend(frame)
                elif not voiced and self.gate_state == 'waiting':
                    outgoing.extend(bytes(len(frame)))
            end_of_speech = self.quiet_bytes >= INPUT_RATE * 2 * 0.35
            target = INPUT_RATE * 2 * (0.55 if gated else 0.8)
            if self.probe and (len(self.probe) >= target or end_of_speech or len(self.held) >= MAX_PCM_MESSAGE):
                if outgoing:
                    await self._forward_audio(outgoing)
                    outgoing.clear()
                await self._finish_probe()
            if end_of_speech:
                self._reset_gate()
        if outgoing:
            await self._forward_audio(outgoing)

    async def _forward_audio(self, pcm):
        if not pcm:
            return
        item = self.speech_item
        await self._send({'type': 'input_audio_buffer.append', 'audio': base64.b64encode(pcm).decode('ascii')})
        self.received_audio = True
        now = asyncio.get_running_loop().time()
        # Server VAD needs audio from this speech turn before its first image.
        if (item and self.speech_item == item and self.share_camera and self.pending_image
                and (not self.gate_required or self.gate_state == 'open')
                and now - self.frame_time < 2.5 and now - self.sent_at >= 1):
            frame, self.pending_image = self.pending_image, None
            self.sent_at = now
            await self._send({'type': 'input_image_buffer.append', 'image': frame})


async def video_chat_page(_request):
    raise web.HTTPFound(location='/?tab=chat&mode=video')


def request_settings(request):
    return load_settings(env_path=request.app.get(ai_settings.SETTINGS_FILE), video=request.path != '/ws/classroom/duplex')


async def child_audio(http, settings, voice, text):
    pcm = await synthesize(http, settings.tts_url, settings.tts_key, CHILD_MODEL, voice,
                           text, CHILD_STYLE, fmt='pcm', rate=OUTPUT_RATE)
    if not pcm or len(pcm) % 2:
        raise ValueError('童声音频不完整')
    return pcm


async def _omni_pcm(http, settings, text):
    if not settings.ready:
        raise UserError(settings.reason or '实时配音服务尚未配置。')
    headers = {'Authorization': 'Bearer ' + settings.key}
    if settings.workspace_id:
        headers['X-DashScope-WorkSpace'] = settings.workspace_id
    async with http.ws_connect(with_model(settings.url, settings.model), headers=headers) as ws:
        if (await ws.receive_json()).get('type') != 'session.created':
            raise UserError('声音服务没有就绪。')
        update = DuplexBridge.configure(settings)
        update['session'].update(turn_detection=None, instructions='只朗读给定的台词，保留原文。' + VOICE_STYLE)
        await ws.send_json(update)
        ack = await ws.receive_json()
        if ack.get('type') != 'session.updated':
            raise UserError('声音服务没有确认该音色。')
        DuplexBridge.check_voice_ack(ack, update)
        script = f'请只逐字朗读引号中的台词，不要回应台词，也不要添加称呼或开场白：“{text}”'
        await ws.send_json({'type': 'conversation.item.create', 'item': {'type': 'message', 'role': 'user',
                            'content': [{'type': 'input_text', 'text': script}]}})
        await ws.send_json({'type': 'response.create', 'response': {'instructions': script}})
        pcm = bytearray()
        transcript = ''
        while True:
            event = await ws.receive_json()
            if event['type'] == 'response.audio.delta':
                pcm.extend(base64.b64decode(event['delta'], validate=True))
                if len(pcm) > OUTPUT_RATE * 2 * 120:
                    raise UserError('合成语音过长。')
            elif event['type'] == 'response.audio_transcript.delta':
                transcript += event.get('delta', '')
            elif event['type'] == 'response.audio_transcript.done':
                transcript = event.get('transcript') or transcript
            elif event['type'] == 'response.done' and pcm:
                normalized = ''.join(char for char in transcript if char.isalnum()).replace('玩儿', '玩')
                if (normalized == ''.join(char for char in text if char.isalnum()).replace('玩儿', '玩')
                        and len(pcm) % 2 == 0 and event.get('response', {}).get('status', 'completed') == 'completed'):
                    return pcm
                raise UserError('云端没有按台词朗读，请重试。')
            elif event['type'] in {'response.done', 'error'}:
                raise UserError('未能生成该音色的语音。')


async def omni_sample(http, settings):
    return await _omni_pcm(http, settings, PREVIEW_TEXT)


def _wav(pcm):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((1, 2, OUTPUT_RATE, 0, 'NONE', ''))
        wav.writeframes(pcm)
    return buf.getvalue()


async def synthesize_omni_tts(http, settings, voice, text):
    async with asyncio.timeout(30):
        pcm = await _omni_pcm(http, replace(settings, voice=voice), spoken_text(text))
    return _wav(pcm)


async def voice_preview(request):
    settings = request_settings(request)
    voice = request.query.get('voice', '')
    if voice not in video_voices(settings) or not settings.ready:
        raise web.HTTPBadRequest(text='该声音暂不可试听。')
    try:
        async with asyncio.timeout(25), aiohttp.ClientSession() as http:
            if voice in CHILD_VOICES:
                pcm = await child_audio(http, settings, voice, PREVIEW_TEXT)
            else:
                pcm = await omni_sample(http, replace(settings, voice=voice))
        return web.Response(body=_wav(pcm), content_type='audio/wav',
                            headers={'Cache-Control': 'no-store'})
    except (aiohttp.ClientError, RuntimeError, ValueError, TimeoutError, UserError):
        raise web.HTTPBadGateway(text='试听暂时不可用，请再试一次。') from None


async def realtime_status(request):
    from .classroom import SERVICE
    from .embodied import EMBODIED_SERVICE

    settings = request_settings(request)
    service = request.app.get(EMBODIED_SERVICE)
    if service and service.active_voice in video_voices(settings):
        settings = replace(settings, voice=service.active_voice)
    voices = video_voices(settings)
    # The bundled Omni samples were recorded with this exact realtime model.
    samples = {voice: f'/static/voice-samples/{voice}.wav' for voice in voices
               if voice in CHILD_VOICES or (settings.model == DEFAULT_MODEL and voice in SAMPLE_VOICES)}
    classroom = request.app.get(SERVICE)
    return web.json_response({**settings.public(), 'video_voices': voices, 'preview_text': PREVIEW_TEXT,
                              'wake_available': bool(classroom and classroom.speech.available),
                              'voice_samples': samples},
                             headers={'Cache-Control': 'no-store'})


async def realtime_ws(request):
    socket = web.WebSocketResponse(heartbeat=20, max_msg_size=2_000_000)
    await socket.prepare(request)
    settings = request_settings(request)
    if request.path == '/ws/video-chat':
        from .embodied import EMBODIED_SERVICE
        service = request.app.get(EMBODIED_SERVICE)
        bridge = VideoDuplexBridge(socket, settings, embodied_service=service)
        if service and service.active_voice in bridge.voices and (
                service.active_voice not in CHILD_VOICES or not settings.ready or settings.tts_url):
            bridge.settings = bridge.with_voice(service.active_voice)
    else:
        bridge = DuplexBridge(socket, settings)
    await bridge.emit({'type': 'status', **bridge.settings.public()})
    try:
        async for msg in socket:
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    await bridge.fail('消息格式无效')
                    continue
                await bridge.handle(data)
                if bridge._closing:
                    break
            elif msg.type == aiohttp.WSMsgType.ERROR:
                break
    finally:
        await bridge.close()
    return socket


async def close_bridges(_app):
    await asyncio.gather(*(bridge.close() for bridge in list(_bridges)), return_exceptions=True)


def register(app):
    app.router.add_get('/video-chat', video_chat_page)
    app.router.add_get('/ws/video-chat', realtime_ws)
    app.router.add_get('/ws/classroom/duplex', realtime_ws)
    app.router.add_get('/api/classroom/realtime/status', realtime_status)
    app.router.add_post('/api/classroom/voice-preview', voice_preview)
    app.on_cleanup.append(close_bridges)
    return app
