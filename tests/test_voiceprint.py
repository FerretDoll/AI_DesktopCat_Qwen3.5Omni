import io
import time
import unittest
import wave

import numpy as np

from desktopcat.voiceprint import (
    SHORT_SPEECH,
    VoiceprintEngine,
    extract_embedding,
    pcm_from_wav_or_raw,
)

STUDY_REPLY = "专注学习模式已开启，我现在只听主人说话哦！"


def synth_voice(f0, seconds=2.0, sample_rate=16000, amp=0.4, kind="male", seed=0, noise=0.008, pad_s=0.0):
    """Harmonic stack: male is 125Hz-class and dark, female is 250Hz-class and bright."""
    n = int(seconds * sample_rate)
    t = np.arange(n) / sample_rate
    wave_f = np.zeros(n, dtype=np.float64)
    if kind == "male":
        partials = [(k, (1.0 / k) * np.exp(-0.08 * (k - 1))) for k in range(1, 25)]
    else:
        partials = [
            (k, (0.25 + 0.9 * min(k, 6) / 6.0) * np.exp(-0.04 * max(0, k - 5)))
            for k in range(1, 15)
        ]
    for k, gain in partials:
        freq = f0 * k
        if freq >= sample_rate / 2.0 - 50:
            break
        wave_f += gain * np.sin(2 * np.pi * freq * t + 0.15 * k)
    rng = np.random.default_rng(seed)
    wave_f += rng.normal(0.0, noise, n)
    fade = max(1, int(0.02 * sample_rate))
    ramp = np.linspace(0.0, 1.0, fade)
    wave_f[:fade] *= ramp
    wave_f[-fade:] *= ramp[::-1]
    wave_f *= amp / (np.max(np.abs(wave_f)) + 1e-9)
    if pad_s > 0:
        pad = np.zeros(int(pad_s * sample_rate), dtype=np.float64)
        wave_f = np.concatenate((pad, wave_f, pad))
    return np.clip(np.rint(wave_f * 32767.0), -32768, 32767).astype("<i2").tobytes()


def wav_bytes(pcm, sample_rate=16000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


class VoiceprintTests(unittest.TestCase):
    def setUp(self):
        self.engine = VoiceprintEngine()
        self.owner_clips = [
            synth_voice(125, seconds=1.8, amp=0.35, kind="male", seed=1),
            synth_voice(128, seconds=2.1, amp=0.5, kind="male", seed=2, noise=0.01, pad_s=0.3),
        ]
        self.other_clips = [
            synth_voice(250, seconds=1.9, amp=0.32, kind="female", seed=4),
            synth_voice(246, seconds=2.2, amp=0.48, kind="female", seed=5, noise=0.01),
        ]
        self.owner_probe = synth_voice(123, seconds=2.0, amp=0.42, kind="male", seed=9, noise=0.012, pad_s=0.2)
        self.other_probe = synth_voice(252, seconds=1.7, amp=0.38, kind="female", seed=11, noise=0.012)

    def test_embedding_is_unit_50_and_fast(self):
        extract_embedding(self.owner_probe)
        started = time.perf_counter()
        vector = extract_embedding(self.owner_probe)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.assertEqual(vector.shape, (50,))
        self.assertAlmostEqual(float(np.linalg.norm(vector)), 1.0, places=6)
        self.assertLess(elapsed_ms, 15.0)

    def test_short_speech_is_rejected_and_wav_roundtrip_keeps_pcm(self):
        with self.assertRaises(ValueError) as caught:
            extract_embedding(synth_voice(125, seconds=0.12, kind="male", seed=1))
        self.assertEqual(str(caught.exception), SHORT_SPEECH)

        pcm = self.owner_clips[0]
        decoded, rate = pcm_from_wav_or_raw(wav_bytes(pcm), sample_rate=16000)
        self.assertEqual(rate, 16000)
        self.assertEqual(decoded, pcm)
        raw, raw_rate = pcm_from_wav_or_raw(pcm, sample_rate=16000)
        self.assertEqual(raw, pcm)
        self.assertEqual(raw_rate, 16000)

    def test_enroll_distinguishes_owner_and_other_speaker(self):
        owner = self.engine.enroll("小主人", self.owner_clips)
        other = self.engine.enroll("林老师", self.other_clips, is_owner=False)
        self.assertEqual(owner, {
            "ok": True, "speaker_id": "s1", "name": "小主人", "is_owner": True, "samples": 2,
        })
        self.assertEqual(other["speaker_id"], "s2")
        self.assertFalse(other["is_owner"])
        self.assertEqual(self.engine.list_speakers(), [
            {"speaker_id": "s1", "name": "小主人", "is_owner": True, "samples": 2},
            {"speaker_id": "s2", "name": "林老师", "is_owner": False, "samples": 2},
        ])

        heard_owner = self.engine.identify(self.owner_probe)
        heard_other = self.engine.identify(self.other_probe)
        self.assertTrue(heard_owner["recognized"])
        self.assertEqual(heard_owner["speaker_id"], "s1")
        self.assertEqual(heard_owner["name"], "小主人")
        self.assertTrue(heard_owner["is_owner"])
        self.assertGreaterEqual(heard_owner["similarity"], 0.78)
        self.assertTrue(heard_other["recognized"])
        self.assertEqual(heard_other["name"], "林老师")
        self.assertFalse(heard_other["is_owner"])
        self.assertGreaterEqual(heard_other["similarity"], 0.78)
        self.assertNotEqual(heard_owner["speaker_id"], heard_other["speaker_id"])

    def test_study_mode_lets_owner_through_and_blocks_everyone_else(self):
        self.engine.enroll("小主人", self.owner_clips)
        self.engine.enroll("林老师", self.other_clips)
        allowed = self.engine.check_study_gate(self.owner_probe, study_mode=True)
        blocked = self.engine.check_study_gate(self.other_probe, study_mode=True)
        self.assertTrue(allowed["allowed"])
        self.assertTrue(allowed["is_owner"])
        self.assertEqual(allowed["name"], "小主人")
        self.assertFalse(blocked["allowed"])
        self.assertFalse(blocked["is_owner"])
        self.assertEqual(blocked["reason"], "non_owner_in_study_mode")
        self.assertEqual(blocked["reply"], STUDY_REPLY)

        opened = self.engine.check_study_gate(self.other_probe, study_mode=False)
        self.assertTrue(opened["allowed"])
        self.assertEqual(opened["name"], "林老师")
        self.assertNotIn("reply", opened)

    def test_new_owner_replaces_the_previous_one_and_clear_wipes_gallery(self):
        self.engine.enroll("小主人", self.owner_clips)
        promoted = self.engine.enroll("林老师", self.other_clips, is_owner=True)
        self.assertTrue(promoted["is_owner"])
        self.assertEqual(
            [(item["name"], item["is_owner"]) for item in self.engine.list_speakers()],
            [("小主人", False), ("林老师", True)],
        )
        removed = self.engine.delete_speaker("s1")
        self.assertEqual(removed, {"ok": True, "removed": 1})
        self.assertEqual([item["speaker_id"] for item in self.engine.list_speakers()], ["s2"])
        missing = self.engine.delete_speaker("s1")
        self.assertEqual(missing, {"ok": False, "removed": 0})

        cleared = self.engine.delete_speaker()
        self.assertEqual(cleared, {"ok": True, "removed": 1})
        self.assertEqual(self.engine.list_speakers(), [])
        unknown = self.engine.identify(self.owner_probe)
        self.assertEqual(unknown["name"], "陌生声音")
        self.assertEqual(unknown["speaker_id"], "")
        self.assertFalse(unknown["recognized"])
        self.assertFalse(unknown["has_owner"])
        # No owner enrolled, so study mode does not lock the microphone.
        opened = self.engine.check_study_gate(self.other_probe, study_mode=True)
        self.assertTrue(opened["allowed"])
        self.assertEqual(opened["name"], "陌生声音")


if __name__ == "__main__":
    unittest.main()
