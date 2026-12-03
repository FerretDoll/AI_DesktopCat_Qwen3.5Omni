import io
import time
import sqlite3
import tempfile
import unittest
from pathlib import Path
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

    def test_reenrolling_same_owner_keeps_id_and_uses_the_new_model(self):
        class SpeakerModel:
            vector = np.eye(192, dtype=np.float32)[0]

            def embedding(self, _pcm):
                return self.vector

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'voice.db'
            old = VoiceprintEngine(db_path=db)
            owner = old.enroll('主人', self.owner_clips, role='owner')
            previous_scope = old.profile_id(owner['speaker_id'])
            old.close()

            model = SpeakerModel()
            upgraded = VoiceprintEngine(db_path=db, models=model)
            try:
                self.assertFalse(upgraded.list_speakers()[0]['neural_ready'])
                self.assertTrue(upgraded.check_study_gate(self.owner_probe, study_mode=True)['allowed'])
                result = upgraded.enroll('主人', self.owner_clips, role='owner')
                self.assertEqual(result['speaker_id'], owner['speaker_id'])
                self.assertEqual(upgraded.profile_id(result['speaker_id']), previous_scope)
                self.assertTrue(upgraded.list_speakers()[0]['neural_ready'])
            finally:
                upgraded.close()

            reopened = VoiceprintEngine(db_path=db, models=model)
            try:
                self.assertTrue(reopened.check_study_gate(self.owner_probe, study_mode=True)['allowed'])
                model.vector = np.eye(192, dtype=np.float32)[1]
                self.assertFalse(reopened.check_study_gate(self.owner_probe, study_mode=True)['allowed'])
            finally:
                reopened.close()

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
            "role": "owner", "is_family": False, "updated": False, "matched_by": None,
        })
        self.assertEqual(other["speaker_id"], "s2")
        self.assertFalse(other["is_owner"])
        self.assertEqual(self.engine.list_speakers(), [
            {"speaker_id": "s1", "name": "小主人", "role": "owner", "is_owner": True, "is_family": False, "samples": 2},
            {"speaker_id": "s2", "name": "林老师", "role": "guest", "is_owner": False, "is_family": False, "samples": 2},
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

    def test_sqlite_persistence_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "voice.db"
            first = VoiceprintEngine(db_path=db)
            first.enroll("小主人", self.owner_clips)
            first.enroll("林老师", self.other_clips)
            first.close()

            second = VoiceprintEngine(db_path=db)
            try:
                self.assertEqual(
                    [(s["speaker_id"], s["name"], s["is_owner"]) for s in second.list_speakers()],
                    [("s1", "小主人", True), ("s2", "林老师", False)],
                )
                gate_owner = second.check_study_gate(self.owner_probe, study_mode=True)
                gate_other = second.check_study_gate(self.other_probe, study_mode=True)
                self.assertTrue(gate_owner["allowed"])
                self.assertFalse(gate_other["allowed"])
                third = second.enroll("张同学", [synth_voice(380, kind="female")], role="family")
                self.assertEqual(third["speaker_id"], "s3")
                second.delete_speaker("s2")
            finally:
                second.close()

            reloaded = VoiceprintEngine(db_path=db)
            try:
                self.assertEqual([s["speaker_id"] for s in reloaded.list_speakers()], ["s1", "s3"])
                self.assertEqual([s["role"] for s in reloaded.list_speakers()], ["owner", "family"])
            finally:
                reloaded.close()
        # No owner enrolled, so study mode does not lock the microphone.
        opened = self.engine.check_study_gate(self.other_probe, study_mode=True)
        self.assertTrue(opened["allowed"])
        self.assertEqual(opened["name"], "陌生声音")

    def test_legacy_roles_and_five_second_reenrollment(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE enrolled_speakers (speaker_id TEXT PRIMARY KEY, name TEXT NOT NULL, "
                           "is_owner INTEGER NOT NULL, samples INTEGER NOT NULL, embedding_blob BLOB NOT NULL, "
                           "created_at REAL NOT NULL)")
                for index, clips in enumerate((self.owner_clips, self.other_clips), 1):
                    blob = extract_embedding(clips[0]).astype("<f8").tobytes()
                    db.execute("INSERT INTO enrolled_speakers VALUES (?,?,?,?,?,?)",
                               (f"s{index}", f"用户{index}", int(index == 1), 1, blob, index))
            engine = VoiceprintEngine(db_path=path)
            self.assertEqual([s["role"] for s in engine.list_speakers()], ["owner", "guest"])
            identity = engine.profile_id("s2")
            clip = synth_voice(250, seconds=5, kind="female")
            result = engine.enroll("家庭称呼", [clip], role="family")
            self.assertEqual((result["speaker_id"], result["matched_by"], result["updated"]), ("s2", "biometric", True))
            by_name = engine.enroll(" 家庭称呼 ", [synth_voice(380, kind="female")])
            self.assertEqual((by_name["speaker_id"], by_name["matched_by"], by_name["role"]), ("s2", "name", "family"))
            engine.close()
            reopened = VoiceprintEngine(db_path=path)
            self.addCleanup(reopened.close)
            self.assertEqual(reopened.profile_id("s2"), identity)
            family = reopened.check_study_gate(synth_voice(380, kind="female"), study_mode=True)
            self.assertTrue(family["is_family"])
            self.assertFalse(family["allowed"])
            self.assertFalse(family["is_owner"])

    def test_dc_offset_and_silence_padding_preserve_accuracy(self):
        self.engine.enroll("主人", self.owner_clips)
        self.engine.enroll("访客", self.other_clips)
        raw = np.frombuffer(synth_voice(126, seconds=0.8, amp=0.25, kind="male", seed=21, pad_s=1.0), dtype="<i2")
        dc_biased = np.clip(raw.astype(np.int32) + 3200, -32768, 32767).astype("<i2").tobytes()
        heard = self.engine.identify(dc_biased)
        self.assertTrue(heard["recognized"])
        self.assertTrue(heard["is_owner"])
        self.assertGreaterEqual(heard["similarity"], 0.78)

    def test_owner_multi_microphone_templates_persist_and_match_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "multi.db"
            eng = VoiceprintEngine(db_path=db)
            mic_a = synth_voice(125, seconds=1.6, kind="male", seed=1)
            # Simulated second microphone with very different spectral tilt (e.g. laptop vs PDM).
            mic_b = synth_voice(195, seconds=1.6, kind="female", seed=2)
            stranger = synth_voice(380, seconds=1.6, kind="female", seed=3)
            eng.enroll("主人", [mic_a], role="owner")
            eng.enroll("主人", [mic_b], role="owner")
            eng.close()

            reloaded = VoiceprintEngine(db_path=db)
            self.addCleanup(reloaded.close)
            self.assertTrue(reloaded.check_study_gate(mic_a, study_mode=True)["allowed"])
            self.assertTrue(reloaded.check_study_gate(mic_b, study_mode=True)["allowed"])
            self.assertFalse(reloaded.check_study_gate(stranger, study_mode=True)["allowed"])


if __name__ == "__main__":
    unittest.main()
