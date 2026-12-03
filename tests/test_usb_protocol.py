import asyncio
import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path
from threading import Event
from unittest.mock import patch

from desktopcat.reports import FONT_PATH
from desktopcat.usb import REPLY_TIMEOUT, SERIAL_LIMITS, STALL_TIMEOUT
from usb_test_server import Device, screen_pixels


class Port(io.BytesIO):
    is_open = True
    def __init__(self, data):
        super().__init__(data)
        self.sent = bytearray()
        self.resets = 0

    def write(self, data):
        self.sent.extend(data)
        return len(data)

    def reset_input_buffer(self):
        self.resets += 1
        self.seek(0, io.SEEK_END)

    def feed(self, data):
        offset = self.tell()
        self.seek(0, io.SEEK_END)
        super().write(data)
        self.seek(offset)


def packet(seq, kind, data):
    return f'@USB {seq} {kind} {len(data)}\n'.encode() + data + b'\n'


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_duplex_services_waiting_mic_before_play_and_camera(self):
        device = Device()
        device.buffered_media = device.full_duplex = True
        with patch.object(device, 'exchange', return_value=('OK', b'fixture')) as exchange:
            await asyncio.gather(device.request('PLAY 2', b'ab'), device.request('CAMERA'),
                                 device.request('MIC'))
        self.assertEqual([call.args[0] for call in exchange.call_args_list],
                         ['MIC POLL', 'PLAY 2', 'CAMERA'])

    async def test_stop_runs_after_current_packet_and_invalidates_queued_retry_and_late_play(self):
        device = Device()
        device.buffered_media = device.full_duplex = True
        wire_busy, release_wire, first_play = Event(), Event(), Event()
        calls = []

        def exchange(command, _):
            calls.append(command)
            if command == 'PLAY 192':
                first_play.set()
                return 'OK', b'WAIT'
            if command == 'CAMERA':
                wire_busy.set()
                if not release_wire.wait(2):
                    raise AssertionError('serial fixture did not resume')
                return 'JPEG', b'frame'
            if command == 'MIC POLL':
                return 'PCM', bytes(3200)
            return 'OK', b'confirmed'

        with patch.object(device, 'exchange', side_effect=exchange):
            waiting = asyncio.create_task(device.request('PLAY 384', bytes(384), playback_epoch=0))
            self.assertTrue(await asyncio.to_thread(first_play.wait, 1))
            camera = asyncio.create_task(device.request('CAMERA'))
            try:
                self.assertTrue(await asyncio.to_thread(wire_busy.wait, 1))
                queued = asyncio.create_task(device.request('PLAY 6', bytes(6), playback_epoch=0))
                mic = asyncio.create_task(device.request('MIC'))
                control = asyncio.create_task(device.request('STATUS'))
                await asyncio.sleep(0)
                stop = asyncio.create_task(device.request('STOPAUDIO', playback_epoch=1))
                await asyncio.sleep(0)
                with self.assertRaisesRegex(RuntimeError, '播放已停止'):
                    await device.request('PLAY 8', bytes(8), playback_epoch=0)
            finally:
                release_wire.set()
            await asyncio.wait_for(asyncio.gather(camera, mic, control, stop), 2)
            for job in (waiting, queued):
                with self.assertRaisesRegex(RuntimeError, '播放已停止'):
                    await job
            await device.request('PLAY 10', bytes(10), playback_epoch=1)
        self.assertEqual(calls[:3], ['PLAY 192', 'CAMERA', 'STOPAUDIO'])
        self.assertEqual(calls[3], 'MIC POLL')
        self.assertCountEqual(calls[3:], ['MIC POLL', 'STATUS', 'PLAY 10'])

    async def test_reserved_slots_and_queue_bound_under_a_playback_burst(self):
        device = Device()
        device.buffered_media = True
        entered, release = Event(), Event()
        calls = []

        def exchange(command, _):
            calls.append(command)
            if command == 'STATUS':
                entered.set()
                if not release.wait(2):
                    raise AssertionError('serial fixture did not resume')
            return ('JPEG', b'latest') if command == 'CAMERA' else ('OK', b'fixture')

        with patch.object(device, 'exchange', side_effect=exchange):
            status = asyncio.create_task(device.request('STATUS'))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                actions = ['PLAY 2'] * SERIAL_LIMITS['play'] + ['MIC', 'CAMERA', 'SERVO 2 94']
                jobs = [asyncio.create_task(device.request(cmd, bytes(2) if cmd.startswith('PLAY') else None))
                        for cmd in actions]
                await asyncio.sleep(0)
                with self.assertRaisesRegex(RuntimeError, '队列已满'):
                    await device.request('PLAY 2', bytes(2))
            finally:
                release.set()
            await asyncio.wait_for(asyncio.gather(status, *jobs), 2)
            self.assertEqual((await device.request('CAMERA'))[1], b'latest')
            with self.assertRaisesRegex(ValueError, 'not owner'):
                def reject():
                    raise ValueError('not owner')
                await device.request('CAMERA', check=reject)
        self.assertEqual(calls.count('CAMERA'), 1)
        self.assertTrue(all(calls.index(cmd) < 8 for cmd in ('MIC POLL', 'CAMERA', 'SERVO 2 94')), calls)

    async def test_backpressure_and_half_duplex_leave_camera_slots_available(self):
        device = Device()
        device.buffered_media = True
        device.play_block_bytes = 3200
        playing, play_attempts, mic_attempts = True, 0, 0
        first_mic = asyncio.Event()
        loop = asyncio.get_running_loop()
        calls = []

        def exchange(command, _):
            nonlocal playing, play_attempts, mic_attempts
            calls.append(command)
            if command == 'PLAY 3200':
                play_attempts += 1
                return 'OK', b'queued' if 'CAMERA' in calls and play_attempts > 1 else b'WAIT'
            if command == 'DRAIN':
                playing = False
                return 'OK', b'drained'
            if command == 'MIC POLL':
                mic_attempts += 1
                loop.call_soon_threadsafe(first_mic.set)
                return ('OK', b'WAIT') if playing or mic_attempts < 3 else ('PCM', b'\x01\x00' * 1600)
            if command == 'CAMERA':
                return 'JPEG', b'frame'
            raise AssertionError(command)

        with patch.object(device, 'exchange', side_effect=exchange):
            speaker = asyncio.create_task(device.request('PLAY 3200', bytes(3200)))
            microphone = asyncio.create_task(device.request('MIC'))
            await asyncio.wait_for(first_mic.wait(), 1)
            self.assertEqual(await device.request('CAMERA'), ('JPEG', b'frame'))
            self.assertFalse(microphone.done())
            self.assertEqual(await speaker, ('OK', b'queued'))
            self.assertLess(calls.index('CAMERA'), len(calls) - 1)
            self.assertGreaterEqual(play_attempts, 2)
            self.assertEqual(await device.request('DRAIN'), ('OK', b'drained'))
            device._latest_camera = None  # Force a new USB frame rather than a cache hit.
            camera, mic = await asyncio.wait_for(asyncio.gather(device.request('CAMERA'), microphone), 1)
            self.assertEqual(camera, ('JPEG', b'frame'))
            self.assertEqual(mic, ('PCM', b'\x01\x00' * 1600))
            self.assertGreaterEqual(mic_attempts, 3)

    async def test_legacy_dma_tail_pauses_mic_but_not_camera(self):
        device = Device()
        calls = []

        def exchange(command, _):
            calls.append(command)
            return {'PLAY 2': ('OK', b'played'), 'MIC': ('PCM', b'ab'), 'CAMERA': ('JPEG', b'image')}[command]

        with patch.object(device, 'exchange', side_effect=exchange):
            await device.request('PLAY 2', b'ab')
            mic = asyncio.create_task(device.request('MIC'))
            self.assertEqual(await device.request('CAMERA'), ('JPEG', b'image'))
            self.assertFalse(mic.done())
            self.assertEqual(await asyncio.wait_for(mic, 1), ('PCM', b'ab'))
        self.assertEqual(calls, ['PLAY 2', 'CAMERA', 'MIC'])


class ProtocolTests(unittest.TestCase):
    def device(self, data):
        device = Device()
        device.port = Port(data)
        return device

    def test_ignores_boot_logs_and_stale_replies(self):
        data = b'[BOOT] ready\n' + packet(0, 'OK', b'old') + packet(1, 'OK', b'{"firmware":"usb-test-1"}')
        device = self.device(data)
        kind, payload = device.exchange('STATUS')
        self.assertEqual(json.loads(payload)['firmware'], 'usb-test-1')
        self.assertEqual(device.port.sent, b'1 STATUS\n')

    def test_binary_newlines_are_not_packet_delimiters(self):
        data = b'\xff\xd8\n@USB 900 ERR 2\n\x00\xff\xd9'
        device = self.device(packet(1, 'JPEG', data))
        self.assertEqual(device.exchange('CAMERA'), ('JPEG', data))

    def test_empty_reads_allow_fragmented_headers_and_payloads(self):
        device = self.device(b'jpeg\n')
        port = device.port
        with patch.object(port, 'readline', side_effect=[b'@US', b'', b'B 1 JPEG 4\n']), \
             patch.object(port, 'read', side_effect=[b'', b'j', b'', b'peg', b'\n']), \
             patch('desktopcat.usb.time') as clock:
            clock.monotonic.side_effect = count(step=0.5)
            self.assertEqual(device.exchange('CAMERA'), ('JPEG', b'jpeg'))
        self.assertEqual(port.resets, 0)

    def test_truncated_binary_times_out_flushes_and_recovers(self):
        device = self.device(b'@USB 1 PCM 20\n123')
        with patch('desktopcat.usb.time') as clock:
            clock.monotonic.side_effect = count()
            with self.assertRaisesRegex(TimeoutError, 'USB 回传超时'):
                device.exchange('MIC')
        self.assertEqual(device.port.resets, 1)
        device.port.feed(packet(2, 'JPEG', b'next image'))
        self.assertEqual(device.exchange('CAMERA'), ('JPEG', b'next image'))

    def test_partial_header_times_out_and_flushes(self):
        device = self.device(b'@USB 1 JPEG ')
        with patch('desktopcat.usb.time') as clock:
            clock.monotonic.side_effect = count()
            with self.assertRaisesRegex(TimeoutError, '设备没有回复'):
                device.exchange('CAMERA')
        self.assertEqual(device.port.resets, 1)

    def test_firmware_error_propagates(self):
        device = self.device(packet(1, 'ERR', b'camera unavailable'))
        with self.assertRaisesRegex(RuntimeError, 'camera unavailable'):
            device.exchange('CAMERA')
        self.assertEqual(device.port.resets, 0)

    def test_play_waits_for_ack_between_hwcdc_safe_chunks(self):
        pcm = bytes(range(256)) + bytes(range(194))
        replies = b''.join(packet(seq, 'OK', b'played') for seq in range(1, 4))
        device = self.device(replies)
        self.assertEqual(device.exchange('PLAY 450', pcm), ('OK', b'played'))
        self.assertEqual(device.port.sent,
                         b'1 PLAY 192\n' + pcm[:192] + b'2 PLAY 192\n' + pcm[192:384]
                         + b'3 PLAY 66\n' + pcm[384:])

        device = self.device(packet(1, 'ERR', b'PCM incomplete'))
        with self.assertRaisesRegex(RuntimeError, 'PCM incomplete'):
            device.exchange('PLAY 450', pcm)
        self.assertEqual(device.port.sent, b'1 PLAY 192\n' + pcm[:192])

    def test_upgraded_screen_and_play_use_negotiated_tx_blocks_with_short_writes(self):
        pixels = b'\xab\xcd' * 1800
        pcm = bytes(3200)
        device = self.device(packet(1, 'OK', b'READY') + packet(1, 'OK', b'NEXT') +
                             packet(1, 'OK', b'displayed') + packet(2, 'OK', b'queued'))
        device.buffered_media = True
        device.play_block_bytes = 3200
        write = device.port.write
        with patch.object(device.port, 'write', side_effect=lambda data: write(data[:300])):
            self.assertEqual(device.exchange('SCREEN', pixels), ('OK', b'displayed'))
            self.assertEqual(device.exchange('PLAY 3200', pcm), ('OK', b'queued'))
        self.assertEqual(device.port.sent, b'1 SCREEN STREAM\n' + pixels + b'2 PLAY 3200\n' + pcm)

    def test_bad_play_boundary_discards_tail_and_skips_remaining_chunks(self):
        device = self.device(packet(1, 'OK', b'played')[:-1] + b'xpartial tail\n')
        pcm = bytes(400)
        with self.assertRaisesRegex(ValueError, 'USB 数据边界损坏'):
            device.exchange('PLAY 400', pcm)
        self.assertEqual(device.port.sent, b'1 PLAY 192\n' + pcm[:192])
        self.assertEqual(device.port.resets, 1)
        device.port.feed(packet(2, 'JPEG', b'next image'))
        self.assertEqual(device.exchange('CAMERA'), ('JPEG', b'next image'))

    def test_servo_thread_cannot_interrupt_a_camera_frame(self):
        replies = packet(1, 'JPEG', b'picture') + packet(2, 'OK', b'moved')
        device = self.device(replies)
        reading, resume, moving = Event(), Event(), Event()
        read = device.port.read

        def pause_read(size):
            if not reading.is_set():
                reading.set()
                if not resume.wait(2):
                    raise AssertionError('camera read did not resume')
            return read(size)

        def move():
            moving.set()
            return device.exchange('SERVO 2 95')

        with patch.object(device.port, 'read', side_effect=pause_read), ThreadPoolExecutor(2) as pool:
            camera = pool.submit(device.exchange, 'CAMERA')
            try:
                self.assertTrue(reading.wait(2))
                servo = pool.submit(move)
                self.assertTrue(moving.wait(2))
                with self.assertRaises(TimeoutError):
                    servo.result(timeout=0.05)
                self.assertEqual(device.port.sent, b'1 CAMERA\n')
            finally:
                resume.set()
            self.assertEqual(camera.result(timeout=2), ('JPEG', b'picture'))
            self.assertEqual(servo.result(timeout=2), ('OK', b'moved'))

    def test_close_waits_between_play_chunks(self):
        replies = packet(1, 'OK', b'played') + packet(2, 'OK', b'played')
        device = self.device(replies)
        port = device.port
        between_chunks, resume, closing = Event(), Event(), Event()
        exchange = device._exchange

        def pause_first_chunk(command, data):
            result = exchange(command, data)
            if not between_chunks.is_set():
                between_chunks.set()
                if not resume.wait(2):
                    raise AssertionError('play did not resume')
            return result

        def close():
            closing.set()
            device.close()

        with patch.object(device, '_exchange', side_effect=pause_first_chunk), ThreadPoolExecutor(2) as pool:
            play = pool.submit(device.exchange, 'PLAY 200', bytes(200))
            try:
                self.assertTrue(between_chunks.wait(2))
                disconnect = pool.submit(close)
                self.assertTrue(closing.wait(2))
                with self.assertRaises(TimeoutError):
                    disconnect.result(timeout=0.05)
                self.assertFalse(port.closed)
            finally:
                resume.set()
            self.assertEqual(play.result(timeout=2), ('OK', b'played'))
            disconnect.result(timeout=2)
        self.assertTrue(port.closed)
        self.assertIsNone(device.port)

    def test_screen_waits_for_ready_before_binary(self):
        device = self.device(packet(1, 'OK', b'READY') + packet(1, 'OK', b'displayed'))
        self.assertEqual(device.exchange('SCREEN', b'pixels'), ('OK', b'displayed'))
        self.assertEqual(device.port.sent, b'1 SCREEN\npixels')

    def test_screen_failure_does_not_send_pixels(self):
        device = self.device(packet(1, 'ERR', b'no framebuffer'))
        with self.assertRaises(RuntimeError):
            device.exchange('SCREEN', b'pixels')
        self.assertEqual(device.port.sent, b'1 SCREEN\n')

    def test_oversized_frame_rejected(self):
        device = self.device(b'@USB 1 JPEG 99999999\n')
        with self.assertRaises(ValueError):
            device.exchange('CAMERA')

    def test_chinese_screen_matches_firmware_dimensions(self):
        exists = Path.exists
        with patch.object(Path, 'exists', lambda path: path == FONT_PATH and exists(path)):
            pixels = screen_pixels('你好，知学侠机器人')
        self.assertEqual(len(pixels), 240 * 284 * 2)

    def test_disconnected_command_fails(self):
        with self.assertRaises(RuntimeError):
            Device().exchange('CENTER')

    def _clock(self, step):
        seen = []

        def monotonic():
            seen.append(len(seen) * step)
            return seen[-1]

        return seen, monotonic

    def test_fast_command_silence_stalls_without_the_full_reply_budget(self):
        device = self.device(b'')
        seen, monotonic = self._clock(0.25)
        with patch('desktopcat.usb.time.monotonic', monotonic):
            with self.assertRaisesRegex(TimeoutError, '设备没有回复'):
                device.exchange('MIC')
        self.assertGreaterEqual(seen[-1], STALL_TIMEOUT)
        self.assertLess(seen[-1], REPLY_TIMEOUT)
        self.assertEqual(device.port.resets, 1)

    def test_partial_frame_stalls_before_the_reply_budget(self):
        device = self.device(b'@USB 1 PCM 8\n12')
        seen, monotonic = self._clock(0.25)
        with patch('desktopcat.usb.time.monotonic', monotonic):
            with self.assertRaisesRegex(TimeoutError, 'USB 回传超时'):
                device.exchange('CAMERA')
        self.assertGreaterEqual(seen[-1], STALL_TIMEOUT)
        self.assertLess(seen[-1], REPLY_TIMEOUT)
        self.assertEqual(device.port.resets, 1)

    def test_screen_still_waits_for_the_full_reply_budget(self):
        device = self.device(b'')
        seen, monotonic = self._clock(0.5)
        with patch('desktopcat.usb.time.monotonic', monotonic):
            with self.assertRaisesRegex(TimeoutError, '设备没有回复'):
                device.exchange('SCREEN', b'pixels')
        self.assertGreaterEqual(seen[-1], REPLY_TIMEOUT)
        self.assertEqual(device.port.resets, 1)


if __name__ == '__main__':
    unittest.main()
