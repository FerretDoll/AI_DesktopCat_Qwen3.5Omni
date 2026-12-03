import io
import struct
import unittest
from unittest.mock import AsyncMock, MagicMock
import wave

from desktopcat.synthesis import synthesize


class SynthesisTests(unittest.IsolatedAsyncioTestCase):
    async def download(self, audio, fmt='wav'):
        http = MagicMock()
        post = http.post.return_value.__aenter__.return_value
        post.status = 200
        post.json = AsyncMock(return_value={'output': {'audio': {'url': 'https://fixture.aliyuncs.com/sample'}}})
        get = http.get.return_value.__aenter__.return_value
        get.status = 200
        get.read = AsyncMock(return_value=audio)
        return await synthesize(http, 'https://dashscope.aliyuncs.com/test', 'test-key',
                                'qwen-audio', 'test-voice', '你好', '', fmt=fmt, rate=16000)

    async def test_streaming_wav_reports_the_length_of_its_complete_pcm(self):
        pcm = b'\x01\x02' * 3200
        source = io.BytesIO()
        with wave.open(source, 'wb') as clip:
            clip.setparams((1, 2, 16000, 0, 'NONE', ''))
            clip.writeframes(pcm)
        original = source.getvalue()
        streaming = bytearray(original)
        struct.pack_into('<I', streaming, 4, 0x7fffffff)
        struct.pack_into('<I', streaming, 40, 0x7fffff9a)
        for audio in (original, bytes(streaming)):
            with self.subTest(streaming=audio != original):
                result = await self.download(audio)
                with wave.open(io.BytesIO(result), 'rb') as clip:
                    self.assertEqual(clip.getnframes(), 3200)
                    self.assertEqual(clip.readframes(clip.getnframes()), pcm)
                self.assertEqual(struct.unpack_from('<I', result, 4)[0], len(result) - 8)
        with self.assertRaises(ValueError):
            await self.download(original[:-2])
        self.assertEqual(await self.download(pcm, fmt='pcm'), pcm)
