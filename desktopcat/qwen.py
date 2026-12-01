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
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import aiohttp
from aiohttp import web
from . import ai_settings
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
)
WORKSPACE_ID = ai_settings.SPACE_ID
SAMPLE_VOICES = {'Tina', 'Momo', 'Raymond', 'Cici', 'longanlingxin', *CHILD_VOICES}


def video_voices(settings):
    """Curated Mandarin voices from the Model Studio Omni voice list."""
    voices = {}
    if settings.model.startswith('qwen3.8-omni-') and (settings.tts_url or not settings.ready):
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
    if video and model.startswith('qwen3.8-omni-'):
        try:
            tts_url, tts_key, _, _ = synthesis_settings(path, environ)
        except ValueError:
            pass
        if tts_url and not cfg.get('CLASSROOM_REALTIME_VOICE'):
            voice = ai_settings.TTS_VOICE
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
                    if self.phase in {'connecting', 'updating_voice'}:
                        await self.inbox.put(event)
                    else:
                        await self.fail(public_error(event, self.settings))
                elif kind in {'session.created', 'session.updated'}:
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
                    '自然停顿，每次一两句就等对方接话，偶尔轻声喵一下。'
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

class VideoDuplexBridge(DuplexBridge):
    perception = '你能听到对方说话，也能看到对方说话时的摄像头画面。结合最新画面自然回答，看不清时请对方调整镜头。'

    def __init__(self, browser, settings):
        super().__init__(browser, settings)
        self.voices = video_voices(settings)
        self.mic_enabled = False
        self.received_audio = False
        self.speech_item = ''
        self.pending_image = None
        self.frame_time = self.sent_at = float('-inf')
        self.child_response = ''
        self.child_voice = ''
        self.reply_text = ''
        self.narration = None

    @classmethod
    def configure(cls, settings):
        if settings.voice not in CHILD_VOICES:
            return super().configure(settings)
        # Omni sees and hears the turn. Its text response goes to the child TTS voice.
        update = super().configure(replace(settings, voice='Tina'))
        update['session']['modalities'] = ['text']
        return update

    async def stop_narration(self):
        if self.narration:
            self.narration.cancel()
            await asyncio.gather(self.narration, return_exceptions=True)
            self.narration = None

    async def narrate(self, response, voice, text):
        try:
            async with asyncio.timeout(30):
                pcm = await child_audio(self.http, self.settings, voice, text)
            for offset in range(0, len(pcm), 32_000):
                await self.emit({'type': 'response.audio.delta', 'response_id': response,
                                 'delta': base64.b64encode(pcm[offset:offset + 32_000]).decode('ascii')})
        except (aiohttp.ClientError, ValueError, RuntimeError, TimeoutError):
            await self.emit({'type': 'voice.notice', 'message': '童声配音暂时未能播放，回复已显示在字幕中。'})
        await self.emit({'type': 'response.done', 'response_id': response})

    async def close(self):
        self.pending_image = None
        await self.stop_narration()
        await super().close()

    def check_start(self, data):
        super().check_start(data)
        if data.get('share_camera') is not True:
            raise UserError('请先确认共享摄像头画面。')
        if self.phase == 'closed' and 'voice' in data:
            self.settings = self.with_voice(data['voice'])

    def with_voice(self, voice):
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
                update = self.configure(settings)
                await self._send(update)
                ack = await self._wait('session.updated', self.settings.ready_timeout)
                session = ack.get('session') or {}
                confirmed = (session.get('audio', {}).get('output', {}).get('voice') or session.get('voice'))
                if confirmed and confirmed != update['session']['audio']['output']['voice']:
                    raise UserError('云端未确认所选音色，请重新接通。')
                self.settings = settings
            except UpstreamRejected as exc:
                await self.emit({'type': 'voice.rejected', 'voice': self.settings.voice, 'message': str(exc)})
                return
            finally:
                if not self._closing:
                    self.phase = 'idle'
        await self.emit({'type': 'voice.changed', 'voice': voice})

    async def set_microphone(self, enabled):
        if not isinstance(enabled, bool):
            raise UserError('麦克风状态无效')
        self.mic_enabled = enabled
        if not enabled:
            self.pending_image = None
            if self.received_audio:
                # Let VAD finish speech even when the mic stops mid-word.
                silence = base64.b64encode(bytes(INPUT_RATE * 2)).decode('ascii')
                await self._send({'type': 'input_audio_buffer.append', 'audio': silence})
            self.received_audio = False

    async def handle(self, data):
        kind = data.get('type') if isinstance(data, dict) else None
        if kind not in ('image.append', 'audio.append', 'microphone.set', 'session.voice'):
            return await super().handle(data)
        try:
            if self.phase != 'idle':
                raise UserError('视频通话尚未接通。')
            if kind == 'microphone.set':
                await self.set_microphone(data.get('enabled'))
            elif kind == 'session.voice':
                await self.change_voice(data.get('voice'))
            elif self.mic_enabled:
                if kind == 'audio.append':
                    await self._append_audio(data)
                    self.received_audio = True
                else:
                    decode_jpeg(data.get('jpeg_b64'))
                    self.pending_image = data['jpeg_b64']
                    self.frame_time = asyncio.get_running_loop().time()
        except UserError as exc:
            await self.fail(str(exc))

    async def _on_stream(self, event):
        kind = event.get('type')
        response = event.get('response_id') or (event.get('response') or {}).get('id', '')
        if kind == 'input_audio_buffer.speech_started':
            await self.stop_narration()
            self.child_response = self.reply_text = ''
            self.speech_item = event.get('item_id') or ''
        elif kind == 'input_audio_buffer.speech_stopped':
            self.speech_item = ''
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

    async def _append_audio(self, data):
        item = self.speech_item
        await super()._append_audio(data)
        now = asyncio.get_running_loop().time()
        # Server VAD needs audio from this speech turn before its first image.
        if (item and self.speech_item == item and self.pending_image
                and now - self.frame_time < 2.5 and now - self.sent_at >= 1):
            frame, self.pending_image = self.pending_image, None
            self.sent_at = now
            await self._send({'type': 'input_image_buffer.append', 'image': frame})


async def video_chat_page(_request):
    raise web.HTTPFound(location='/?activity=video')


def request_settings(request):
    return load_settings(env_path=request.app.get(ai_settings.SETTINGS_FILE), video=request.path != '/ws/classroom/duplex')


async def child_audio(http, settings, voice, text):
    pcm = await synthesize(http, settings.tts_url, settings.tts_key, CHILD_MODEL, voice,
                           text, CHILD_STYLE, fmt='pcm', rate=OUTPUT_RATE)
    if not pcm or len(pcm) % 2:
        raise ValueError('童声音频不完整')
    return pcm


async def omni_sample(http, settings):
    headers = {'Authorization': 'Bearer ' + settings.key}
    if settings.workspace_id:
        headers['X-DashScope-WorkSpace'] = settings.workspace_id
    async with http.ws_connect(with_model(settings.url, settings.model), headers=headers) as ws:
        if (await ws.receive_json()).get('type') != 'session.created':
            raise UserError('声音服务没有就绪。')
        update = VideoDuplexBridge.configure(settings)
        update['session'].update(turn_detection=None, instructions='你是试听配音员。只朗读给定的一句台词，保留原文。')
        await ws.send_json(update)
        if (await ws.receive_json()).get('type') != 'session.updated':
            raise UserError('声音服务没有确认该音色。')
        script = f'请只逐字朗读引号中的台词，不要回应台词，也不要添加称呼或开场白：“{PREVIEW_TEXT}”'
        await ws.send_json({'type': 'conversation.item.create', 'item': {'type': 'message', 'role': 'user',
                            'content': [{'type': 'input_text', 'text': script}]}})
        await ws.send_json({'type': 'response.create', 'response': {'instructions': script}})
        pcm = bytearray()
        transcript = ''
        while True:
            event = await ws.receive_json()
            if event['type'] == 'response.audio.delta':
                pcm.extend(base64.b64decode(event['delta'], validate=True))
                if len(pcm) > OUTPUT_RATE * 2 * 15:
                    raise UserError('试听语音过长。')
            elif event['type'] == 'response.audio_transcript.delta':
                transcript += event.get('delta', '')
            elif event['type'] == 'response.audio_transcript.done':
                transcript = event.get('transcript') or transcript
            elif event['type'] == 'response.done' and pcm:
                normalized = ''.join(char for char in transcript if char.isalnum()).replace('玩儿', '玩')
                if normalized == ''.join(char for char in PREVIEW_TEXT if char.isalnum()):
                    return pcm
                raise UserError('云端没有按试听台词朗读，请重试。')
            elif event['type'] in {'response.done', 'error'}:
                raise UserError('未能生成该音色的试听。')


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
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as wav:
            wav.setparams((1, 2, OUTPUT_RATE, 0, 'NONE', ''))
            wav.writeframes(pcm)
        return web.Response(body=buf.getvalue(), content_type='audio/wav',
                            headers={'Cache-Control': 'no-store'})
    except (aiohttp.ClientError, RuntimeError, ValueError, TimeoutError, UserError):
        raise web.HTTPBadGateway(text='试听暂时不可用，请再试一次。') from None


async def realtime_status(request):
    settings = request_settings(request)
    voices = video_voices(settings)
    # The bundled Omni samples were recorded with this exact realtime model.
    samples = {voice: f'/static/voice-samples/{voice}.wav' for voice in voices
               if voice in CHILD_VOICES or (settings.model == DEFAULT_MODEL and voice in SAMPLE_VOICES)}
    return web.json_response({**settings.public(), 'video_voices': voices, 'preview_text': PREVIEW_TEXT,
                              'voice_samples': samples},
                             headers={'Cache-Control': 'no-store'})


async def realtime_ws(request):
    socket = web.WebSocketResponse(heartbeat=20, max_msg_size=2_000_000)
    await socket.prepare(request)
    bridge_type = VideoDuplexBridge if request.path == '/ws/video-chat' else DuplexBridge
    bridge = bridge_type(socket, request_settings(request))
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
