"""Local classroom transport and exclusive access to the robot during a lesson."""

import asyncio
import json
import time
import wave

from aiohttp import WSMsgType, web

from .lesson import Lesson
from .local_media import LocalSpeech, ROOT, binary_field, reference_color
from .safety import COLORS


class ClassroomService:
    def __init__(self, device):
        self.device = device
        self.speech = LocalSpeech()
        self.embodied = None
        self.active = None
        self.robot_owner = None
        self.debug_tab = None
        self.sockets = set()

    async def shutdown(self, _app):
        await asyncio.gather(*(ws.close(code=1001) for ws in tuple(self.sockets)))

    def check_debug_access(self, tab_id=None):
        if self.robot_owner is not None:
            raise web.HTTPConflict(text=json.dumps({'error': '机器人正在上课，请在课堂结束占用后再调试。'},
                                                  ensure_ascii=False), content_type='application/json')
        if tab_id and self.debug_tab and self.debug_tab != tab_id:
            raise web.HTTPConflict(text=json.dumps({'error': '机器人 USB 已被其他页面占用。'},
                                                  ensure_ascii=False), content_type='application/json')

    async def websocket(self, request):
        def learner():
            return self.embodied.accounts.learner(request) if self.embodied else None

        user_id = request.query.get('user_id')
        if user_id is not None and user_id != (learner() or {}).get('user_id', 'guest'):
            raise web.HTTPConflict(text='学习档案已切换，请重新打开课堂。')
        ws = web.WebSocketResponse(max_msg_size=1024 * 1024, heartbeat=30)
        await ws.prepare(request)
        self.sockets.add(ws)
        room = ClassroomConnection(self, ws, learner=learner, scoped_user=user_id)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                try:
                    data = json.loads(msg.data)
                    if not isinstance(data, dict):
                        raise ValueError('课堂消息格式错误。')
                    await room.dispatch(data)
                except (ValueError, OSError, RuntimeError, TimeoutError) as exc:
                    await room.error(str(exc))
        finally:
            self.sockets.discard(ws)
            await room.end()
            if room.pending:
                await asyncio.gather(*room.pending.values(), return_exceptions=True)
        return ws


SERVICE = web.AppKey('classroom_service', ClassroomService)


class ClassroomConnection:
    def __init__(self, service, ws, *, learner=None, scoped_user=None):
        self.service = service
        self.device = service.device
        self.ws = ws
        self.lesson = Lesson()
        self.pending = {}
        self.playback = None
        self.play_version = 0
        self.robot_port = ''
        self.robot_capabilities = {}
        self.user_id = "guest"
        self.learner = learner or (lambda: None)
        self.learner_id = (self.learner() or {}).get('user_id')
        self.scoped_user = scoped_user
        self.last_turn = None

    def _check_learner(self):
        expected = self.scoped_user or self.learner_id
        if expected and expected != (self.learner() or {}).get('user_id', 'guest'):
            raise ValueError('学习档案已切换或结束，请重新打开课堂。')

    async def error(self, message):
        if not self.ws.closed:
            await self.ws.send_json({'type': 'error', 'message': message})

    async def emit(self, speak=True):
        if self.ws.closed:
            return
        state = self.lesson.state()
        state.update(asr_available=self.service.speech.available, robot_connected=bool(self.robot_port),
                     robot_port=self.robot_port,
                     robot_class_ready=bool(self.robot_port and self.robot_capabilities
                                            and all(self.robot_capabilities.values()) and self.service.speech.available))
        if state['mode'] == 'robot' or not speak:
            state['audio_url'] = ''
        await self.ws.send_json(state)
        if speak and self.robot_port and self.lesson.line:
            await self.stop_playback()
            self.playback = asyncio.create_task(self.play_robot(self.lesson.line, self.play_version))

    async def stop_playback(self):
        self.play_version += 1
        playing = self.playback
        if playing:
            await playing
            if self.playback is playing:
                self.playback = None

    async def play_robot(self, line, version):
        try:
            path = ROOT / 'web/audio' / (line + '.wav')
            with wave.open(str(path), 'rb') as wav:
                while self.play_version == version and self.robot_port:
                    block = wav.readframes(1600)
                    if not block:
                        break
                    voice = ' VOICE' if self.device.emotion_display else ''
                    await self.exchange(f'PLAY {len(block)}{voice}', block)
            if self.robot_port and self.device.buffered_media:
                await self.exchange('DRAIN')
        except (OSError, ValueError, RuntimeError, TimeoutError, wave.Error):
            if version == self.play_version:
                if not self.robot_port:
                    await self.emit(False)
                await self.error('机器人语音播放失败，请检查 USB 连接和扬声器。')

    async def exchange(self, command, data=None):
        def check_owner():
            if self.service.robot_owner is not self:
                raise ValueError('请先在课堂连接机器人。')
        lesson = self.lesson
        generation = lesson.generation
        link = self.device.port
        try:
            return await self.device.request(command, data, check=check_owner)
        except OSError as exc:
            notice = 'USB 通信中断，请重新连接机器人。'
            async with self.device.lock:
                if self.service.robot_owner is self and self.device.port is link:
                    await asyncio.to_thread(self.device.close)
                    self.service.robot_owner = None
                    self.robot_port = ''
                    self.robot_capabilities.clear()
                    if self.lesson is lesson and lesson.generation == generation:
                        lesson.generation += 1
                        if lesson.phase != 'paused':
                            lesson.new_task()
                        lesson.notice = notice
                        self.last_turn = None
            raise ConnectionError(notice) from exc

    async def release_robot(self):
        await self.stop_playback()
        if self.service.robot_owner is self and self.robot_port:
            try:
                await self.exchange('STOP')
            except (OSError, RuntimeError, TimeoutError, ValueError):
                pass
        async with self.device.lock:
            if self.service.robot_owner is self:
                await asyncio.to_thread(self.device.close)
                self.service.robot_owner = None
        self.robot_port = ''
        self.robot_capabilities.clear()

    async def end(self):
        self.lesson = Lesson()
        self.last_turn = None
        await self.release_robot()
        if self.service.active is self:
            self.service.active = None

    def claim(self):
        if self.service.active not in (None, self):
            raise ValueError('另一页正在上课，请先结束那一节课。')
        self.service.active = self

    async def dispatch(self, data):
        kind = data.get('type')
        lesson = self.lesson
        if self.service.embodied and kind not in ('session.end', 'playback.stop', 'session.pause'):
            self._check_learner()
            guard = self.service.embodied.policy_block(active=True)
            if guard:
                raise ValueError(guard['reply'])
        if kind == 'session.start':
            activity = data.get('activity', lesson.activity)
            if activity not in ('chat', 'game'):
                raise ValueError('未知课堂活动。')
            self.claim()
            if lesson.phase == 'idle':
                if self.service.embodied:
                    self.user_id = self.scoped_user or self.learner_id or self.service.embodied._chat_identity()[0]
                lesson.activity = activity
                lesson.mode = 'robot' if data.get('mode') == 'robot' else 'laptop'
                lesson.new_task()
            await self.emit()
            return
        if data.get('session_id') != lesson.session_id or data.get('generation') != lesson.generation:
            raise ValueError('这次操作已过期，请使用当前课堂。')
        if kind == 'session.end':
            await self.end()
            await self.emit(False)
            return
        if self.service.active is not self:
            raise ValueError('请先开始体验。')
        if kind == 'activity.switch':
            activity = data.get('activity')
            if activity not in ('chat', 'game') or lesson.phase == 'paused':
                raise ValueError('当前不能切换活动。')
            if lesson.activity != activity:
                lesson.generation += 1
                await self.stop_playback()
                lesson.activity = activity
                self.last_turn = None
                lesson.new_task()
            await self.emit()
        elif kind == 'device.switch':
            mode = data.get('mode')
            if mode not in ('laptop', 'robot'):
                raise ValueError('未知设备。')
            if mode != lesson.mode:
                lesson.generation += 1
                await self.release_robot()
                lesson.mode = mode
                if lesson.phase != 'paused':
                    lesson.new_task()
                self.last_turn = None
            await self.emit(False)
        elif kind == 'session.pause':
            lesson.pause()
            await self.stop_playback()
            await self.emit()
        elif kind == 'playback.stop':
            await self.stop_playback()
            await self.emit(False)
        elif kind == 'session.resume' and lesson.phase == 'paused':
            lesson.new_task()
            await self.emit()
        elif kind == 'task.next' and lesson.phase == 'complete':
            lesson.new_task()
            await self.emit()
        elif kind in ('robot.connect', 'object.observe', 'turn.submit'):
            scope = (lesson.session_id, lesson.generation)
            if scope in self.pending:
                raise ValueError('上一项操作尚在处理。')
            if kind == 'turn.submit' and self.last_turn == (lesson.generation, data.get('task_id'), data.get('turn_id')):
                await self.emit(False)
                return
            if data.get('task_id') != lesson.task_id or data.get('turn_id') != lesson.turn_id:
                raise ValueError('这道题已经切换，请重新作答。')
            self.pending[scope] = asyncio.create_task(self.work(kind, data, lesson, lesson.generation))
        else:
            raise ValueError('当前步骤不能执行这个操作。')

    async def work(self, kind, data, lesson, generation):
        def current():
            return self.lesson is lesson and lesson.generation == generation and not self.ws.closed

        try:
            await self.stop_playback()
            if not current():
                return
            if kind == 'robot.connect':
                if lesson.mode != 'robot':
                    raise ValueError('请先切到机器人模式。')
                async with self.device.lock:
                    if not current():
                        return
                    if self.service.robot_owner is None and self.device.port is not None:
                        raise ValueError('硬件测试台正在使用串口，请先在调试页断开。')
                    if self.service.robot_owner not in (None, self):
                        raise ValueError('机器人正在其他课堂使用。')
                    self.service.robot_owner = self
                    try:
                        port = str(data.get('port', ''))
                        status = await asyncio.to_thread(self.device.connect, port)
                        modules = {'camera': '摄像头', 'microphone': '麦克风', 'speaker': '扬声器'}
                        self.robot_capabilities = {label: isinstance(status, dict) and status.get(key) is True
                                                   for key, label in modules.items()}
                        self.robot_port = port
                    except (OSError, ValueError, RuntimeError, TimeoutError):
                        self.service.robot_owner = None
                        self.robot_port = ''
                        raise
                if current():
                    lesson.notice = 'USB 固件握手成功。'
                    unavailable = [label for label, ready in self.robot_capabilities.items() if not ready]
                    if unavailable:
                        lesson.notice += '等待初始化：' + '、'.join(unavailable) + '。'
                    await self.emit(False)
                return
            if lesson.mode == 'robot' and not self.robot_port:
                raise ValueError('等待机器人连接。也可切回笔记本上课。')
            if kind == 'object.observe':
                if lesson.phase != 'observe':
                    raise ValueError('请先开始下一题。')
                if 'card' in data:
                    color = data['card']
                    if color not in COLORS:
                        raise ValueError('请选择支持的色卡。')
                else:
                    if lesson.mode == 'robot':
                        header, jpeg = await self.exchange('CAMERA')
                        if header != 'JPEG':
                            raise ValueError('机器人没有返回画面。')
                    else:
                        jpeg = binary_field(data.get('jpeg_b64'), 256 * 1024)
                    color = await asyncio.to_thread(reference_color, jpeg)
                if not current():
                    return
                if self.service.embodied:
                    self._check_learner()
                    if guard := self.service.embodied.policy_block():
                        raise ValueError(guard['reply'])
                lesson.observe(color)
            elif kind == 'turn.submit':
                if lesson.phase not in ('answer', 'chat'):
                    raise ValueError('请先选色卡或观察物品。')
                sources = [k for k in ('choice', 'teacher_text', 'robot_record', 'pcm16_b64') if k in data]
                if len(sources) != 1:
                    raise ValueError('每次请选择一种作答方式。')
                if sources[0] == 'choice':
                    text = data['choice']
                    if lesson.phase != 'answer' or text not in COLORS:
                        raise ValueError('请从当前题目的颜色选项中作答。')
                    source = '选项'
                elif sources[0] == 'teacher_text':
                    text = data['teacher_text']
                    if not isinstance(text, str) or not text.strip() or len(text) > 240:
                        raise ValueError('请代录一句简短回答。')
                    source = '教师代录'
                else:
                    if not self.service.speech.available:
                        raise ValueError('本机语音识别未就绪，请使用教师代录。')
                    if sources[0] == 'robot_record' and data['robot_record'] is True and lesson.mode == 'robot':
                        chunks = bytearray()
                        deadline = time.monotonic() + 9
                        while len(chunks) < 96000:
                            if not current():
                                return
                            if time.monotonic() >= deadline:
                                raise ValueError('机器人收音超时，请再试一次。')
                            header, chunk = await self.exchange('MIC')
                            if header != 'PCM' or not chunk or len(chunk) % 2:
                                raise ValueError('机器人没有返回有效语音。')
                            chunks.extend(chunk)
                        pcm, source = bytes(chunks[:96000]), '机器人麦克风'
                    elif sources[0] == 'pcm16_b64' and lesson.mode == 'laptop':
                        pcm = binary_field(data['pcm16_b64'], 256000)
                        source = '笔记本麦克风'
                    else:
                        raise ValueError('作答来源与当前设备不匹配。')
                    text = await asyncio.to_thread(self.service.speech.recognize, pcm)
                if not current():
                    return
                if self.service.embodied:
                    self._check_learner()
                    guard = self.service.embodied.policy_block(text, prioritize_takeover=True)
                    if guard and guard['risk'] != 'adult':
                        raise ValueError(guard['reply'])
                self.last_turn = (generation, lesson.task_id, lesson.turn_id)
                lesson.answer(text, source)
                if self.service.embodied and lesson.phase == 'paused' and lesson.line == 'adult':
                    self.service.embodied.parent.takeover()
                if self.service.embodied and lesson.phase == 'complete':
                    event = lesson.progress.events[lesson.task_id]
                    event['probability'], event['reason'] = self.service.embodied.memory.education.classroom_result(
                        self.user_id, event, lesson.unclear)
                    kind = event['reason'].split(' · ')[0]
                    event['next_kind'] = {'基础巩固': '巩固', '迁移复习': '迁移'}.get(kind, kind)
                    lesson.recommendation = event['reason']
            await self.emit()
        except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
            lost_current_device = (isinstance(exc, ConnectionError) and self.lesson is lesson
                                   and lesson.mode == 'robot' and lesson.generation == generation + 1)
            if lost_current_device:
                await self.emit(False)
            if current() or lost_current_device:
                await self.error(str(exc))
        finally:
            self.pending.pop((lesson.session_id, generation), None)
