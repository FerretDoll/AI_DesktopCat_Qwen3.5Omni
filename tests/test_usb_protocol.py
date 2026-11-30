import io
import json
import unittest
from unittest.mock import patch

from usb_test_server import Device, screen_pixels


class Port(io.BytesIO):
    is_open = True
    def __init__(self, data):
        super().__init__(data)
        self.sent = bytearray()
    def write(self, data):
        self.sent.extend(data)
        return len(data)
    def readline(self, size=-1):
        return super().readline(size)


def packet(seq, kind, data):
    return f'@USB {seq} {kind} {len(data)}\n'.encode() + data + b'\n'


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

    def test_truncated_binary_fails(self):
        device = self.device(b'@USB 1 PCM 20\n123')
        with self.assertRaises(TimeoutError):
            device.exchange('MIC')

    def test_firmware_error_propagates(self):
        device = self.device(packet(1, 'ERR', b'camera unavailable'))
        with self.assertRaisesRegex(RuntimeError, 'camera unavailable'):
            device.exchange('CAMERA')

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
        self.assertEqual(len(screen_pixels('你好，知学侠机器人')), 240 * 284 * 2)

    def test_disconnected_command_fails(self):
        with self.assertRaises(RuntimeError):
            Device().exchange('CENTER')


if __name__ == '__main__':
    unittest.main()
