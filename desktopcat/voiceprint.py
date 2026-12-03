"""Offline voiceprint and an owner-only study-mode gate.

Features are computed in memory from 16-bit PCM. Raw audio is never written
to disk.
"""

import io
import hashlib
import threading
import time
import wave

import numpy as np

from .database import connect
from .identity_roles import name_key, role_fields
from .speaker_models import EMBEDDING_DIM

SHORT_SPEECH = "说话时间太短，请对着麦克风说满 2 秒"
MATCH_THRESHOLD = 0.60
NEURAL_MATCH_THRESHOLD = 0.48
NEURAL_OWNER_THRESHOLD = 0.53
NEURAL_MARGIN = 0.08
N_MELS = 26
N_MFCC = 16
MEL_MIN_HZ = 100.0
MEL_MAX_HZ = 7600.0
FRAME_S = 0.025
HOP_S = 0.010
MIN_VOICED_S = 0.25
PRE_EMPHASIS = 0.95

_FB_CACHE = {}
_DCT_CACHE = {}


def _hz_to_mel(hz):
    return 2595.0 * np.log10(1.0 + np.asarray(hz, dtype=np.float64) / 700.0)


def _mel_to_hz(mel):
    return 700.0 * (np.power(10.0, np.asarray(mel, dtype=np.float64) / 2595.0) - 1.0)


def _mel_filterbank(sample_rate, n_fft):
    key = (int(sample_rate), int(n_fft), N_MELS, MEL_MIN_HZ, MEL_MAX_HZ)
    cached = _FB_CACHE.get(key)
    if cached is not None:
        return cached
    fmax = min(MEL_MAX_HZ, sample_rate / 2.0 - 1.0)
    points = np.linspace(_hz_to_mel(MEL_MIN_HZ), _hz_to_mel(fmax), N_MELS + 2)
    hz = _mel_to_hz(points)
    bins = np.floor((n_fft + 1) * hz / float(sample_rate)).astype(np.int32)
    n_freqs = n_fft // 2 + 1
    for index in range(1, bins.size):
        if bins[index] <= bins[index - 1]:
            bins[index] = bins[index - 1] + 1
    bins = np.clip(bins, 0, n_freqs - 1)
    bank = np.zeros((N_MELS, n_freqs), dtype=np.float64)
    for mel_index in range(N_MELS):
        left, center, right = int(bins[mel_index]), int(bins[mel_index + 1]), int(bins[mel_index + 2])
        if center <= left:
            center = min(left + 1, n_freqs - 1)
        if right <= center:
            right = min(center + 1, n_freqs - 1)
        up = center - left
        down = right - center
        if up > 0:
            bank[mel_index, left:center] = np.arange(up, dtype=np.float64) / up
        if down > 0:
            bank[mel_index, center:right] = np.arange(down, 0, -1, dtype=np.float64) / down
    _FB_CACHE[key] = bank
    return bank


def _dct_matrix():
    cached = _DCT_CACHE.get(N_MFCC)
    if cached is not None:
        return cached
    n = np.arange(N_MELS, dtype=np.float64)
    k = np.arange(N_MFCC, dtype=np.float64)[:, None]
    matrix = np.cos(np.pi * (n + 0.5) * k / N_MELS)
    matrix[0] *= 1.0 / np.sqrt(2.0)
    matrix *= np.sqrt(2.0 / N_MELS)
    _DCT_CACHE[N_MFCC] = matrix
    return matrix


def _l2_normalize(vector):
    vector = np.asarray(vector, dtype=np.float64)
    norm = float(np.linalg.norm(vector))
    if not np.isfinite(norm) or norm < 1e-12:
        raise ValueError(SHORT_SPEECH)
    return vector / norm


def _as_bytes(payload):
    if isinstance(payload, memoryview):
        payload = payload.tobytes()
    if not isinstance(payload, (bytes, bytearray)):
        raise TypeError("音频必须是 PCM16 或 WAV 字节")
    return bytes(payload)


def pcm_from_wav_or_raw(audio_bytes, sample_rate=16000):
    """Decode a WAV byte stream, or pass raw little-endian PCM16 through.

    Returns ``(pcm16_bytes, sample_rate)``. Nothing is written to disk.
    """
    audio_bytes = _as_bytes(audio_bytes)
    sample_rate = int(sample_rate)
    if len(audio_bytes) >= 12 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        with wave.open(io.BytesIO(audio_bytes), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            frames = handle.readframes(handle.getnframes())
        if width == 2:
            samples = np.frombuffer(frames, dtype="<i2").astype(np.float64)
        elif width == 1:
            samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float64) - 128.0) * 256.0
        elif width == 4:
            samples = np.frombuffer(frames, dtype="<i4").astype(np.float64) / 65536.0
        else:
            raise ValueError("仅支持 8/16/32-bit PCM WAV")
        if channels > 1:
            usable = samples.size - (samples.size % channels)
            samples = samples[:usable].reshape(-1, channels).mean(axis=1)
        if rate != sample_rate and samples.size > 1:
            new_len = max(1, int(round(samples.size * float(sample_rate) / float(rate))))
            old_x = np.linspace(0.0, 1.0, samples.size, endpoint=False)
            new_x = np.linspace(0.0, 1.0, new_len, endpoint=False)
            samples = np.interp(new_x, old_x, samples)
            rate = sample_rate
        pcm = np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()
        return pcm, int(rate)
    return audio_bytes, sample_rate


def _pcm_to_float(pcm16_bytes):
    if len(pcm16_bytes) < 2:
        raise ValueError(SHORT_SPEECH)
    if len(pcm16_bytes) % 2:
        pcm16_bytes = pcm16_bytes[:-1]
    samples = np.frombuffer(pcm16_bytes, dtype="<i2").astype(np.float64) / 32768.0
    if samples.size == 0:
        raise ValueError(SHORT_SPEECH)
    return np.ascontiguousarray(samples)


def _frame_view(samples, frame_len, hop):
    count = 1 + (samples.size - frame_len) // hop
    if count <= 0:
        raise ValueError(SHORT_SPEECH)
    shape = (count, frame_len)
    strides = (samples.strides[0] * hop, samples.strides[0])
    framed = np.lib.stride_tricks.as_strided(samples, shape=shape, strides=strides)
    return np.array(framed, dtype=np.float64, copy=True)


def extract_embedding(pcm16_bytes, sample_rate=16000) -> np.ndarray:
    """50-d L2 voiceprint: MFCC mean/std/delta, zero-crossing rate, spectral centroid."""
    sample_rate = int(sample_rate)
    if sample_rate < 8000:
        raise ValueError("sample_rate 过低")
    samples = _pcm_to_float(_as_bytes(pcm16_bytes))
    # Strip microphone DC offset (common on ESP32 PDM mics) so silence frames
    # never inflate frame energy or corrupt zero-crossing rate.
    samples = samples - float(np.mean(samples))
    frame_len = int(round(FRAME_S * sample_rate))
    hop = int(round(HOP_S * sample_rate))
    if frame_len < 8 or hop < 1 or samples.size < frame_len:
        raise ValueError(SHORT_SPEECH)

    frames = _frame_view(samples, frame_len, hop)
    frames -= frames.mean(axis=1, keepdims=True)
    energy = np.mean(frames * frames, axis=1)
    peak = float(np.percentile(energy, 95)) if energy.size >= 5 else (float(energy.max()) if energy.size else 0.0)
    threshold = max(1e-5, 0.08 * peak)
    voiced = frames[energy >= threshold]
    voiced_s = voiced.shape[0] * hop / float(sample_rate)
    if voiced_s < MIN_VOICED_S:
        raise ValueError(SHORT_SPEECH)

    # First-order pre-emphasis lifts vocal-tract formants above low-end rumble.
    emph = np.empty_like(voiced)
    emph[:, 0] = voiced[:, 0]
    emph[:, 1:] = voiced[:, 1:] - PRE_EMPHASIS * voiced[:, :-1]

    window = np.hamming(frame_len).astype(np.float64)
    power = np.abs(np.fft.rfft(emph * window, axis=1)) ** 2
    bank = _mel_filterbank(sample_rate, frame_len)
    mel = np.maximum(power @ bank.T, 1e-10)
    # Log mel energy. The per-frame mean is an overall gain (and DCT-II C0);
    # removing it keeps the 16 coefficients about timbre instead of loudness.
    log_mel = np.log(mel)
    log_mel -= log_mel.mean(axis=1, keepdims=True)
    mfcc = log_mel @ _dct_matrix().T

    mfcc_mean = mfcc.mean(axis=0)
    mfcc_std = mfcc.std(axis=0) * 0.45
    if mfcc.shape[0] >= 3:
        delta = (mfcc[2:] - mfcc[:-2]) * 0.5
        delta_mean = delta.mean(axis=0) * 0.35
    elif mfcc.shape[0] == 2:
        delta_mean = (mfcc[1] - mfcc[0]) * 0.35
    else:
        delta_mean = np.zeros(N_MFCC, dtype=np.float64)

    signs = np.sign(voiced)
    signs[signs == 0.0] = 1.0
    zcr_mean = float(np.mean(signs[:, 1:] * signs[:, :-1] < 0.0))
    freqs = np.fft.rfftfreq(frame_len, d=1.0 / sample_rate)
    centroid = (power * freqs).sum(axis=1) / np.maximum(power.sum(axis=1), 1e-12)
    centroid_mean = float(np.mean(centroid) / (sample_rate / 2.0))

    embedding = np.concatenate((mfcc_mean, mfcc_std, delta_mean, [zcr_mean, centroid_mean]))
    if embedding.size != 50:
        raise RuntimeError("声纹维度异常")
    return _l2_normalize(embedding)


class VoiceprintEngine:
    """Local speaker enroll, cosine identify, SQLite persistence, and study-mode owner gate."""

    def __init__(self, db_path=None, *, db_key=None, models=None):
        self._lock = threading.RLock()
        self._db = None
        self._speakers = {}
        self._next_id = 1
        self.models = models
        if db_path is not None:
            self._init_db(db_path, db_key)

    def _init_db(self, db_path, db_key):
        self._db = connect(db_path, key=db_key, timeout=10.0)
        with self._db:
            self._db.execute("PRAGMA secure_delete=ON")
            self._db.execute("""
                CREATE TABLE IF NOT EXISTS enrolled_speakers (
                    speaker_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    is_owner INTEGER NOT NULL,
                    samples INTEGER NOT NULL,
                    embedding_blob BLOB NOT NULL,
                    created_at REAL NOT NULL,
                    role TEXT NOT NULL DEFAULT 'guest'
                )
            """)
            if not any(row["name"] == "role" for row in self._db.execute("PRAGMA table_info(enrolled_speakers)")):
                self._db.execute("ALTER TABLE enrolled_speakers ADD COLUMN role TEXT NOT NULL DEFAULT 'guest'")
                self._db.execute("UPDATE enrolled_speakers SET role='owner' WHERE is_owner=1")
            if not any(row["name"] == "templates_blob" for row in self._db.execute("PRAGMA table_info(enrolled_speakers)")):
                self._db.execute("ALTER TABLE enrolled_speakers ADD COLUMN templates_blob BLOB")
            if not any(row["name"] == "eres2netv2_blob" for row in self._db.execute("PRAGMA table_info(enrolled_speakers)")):
                self._db.execute("ALTER TABLE enrolled_speakers ADD COLUMN eres2netv2_blob BLOB")
        self._load_from_db()

    @staticmethod
    def _decode_templates(embedding_blob, templates_blob=None):
        templates = []
        if templates_blob:
            raw = bytes(templates_blob)
            if len(raw) >= 50 * 8 and len(raw) % (50 * 8) == 0:
                arr = np.frombuffer(raw, dtype="<f8").reshape(-1, 50)
                templates = [vec.copy() for vec in arr]
        if not templates and embedding_blob and len(embedding_blob) == 50 * 8:
            templates = [np.frombuffer(bytes(embedding_blob), dtype="<f8").copy()]
        return templates

    @staticmethod
    def _merge_templates(existing, new_vec, max_templates=4):
        merged = [vec.copy() for vec in existing]
        for idx, vec in enumerate(merged):
            if float(np.dot(vec, new_vec)) >= 0.90:
                merged[idx] = _l2_normalize(vec + new_vec)
                return merged
        merged.append(new_vec.copy())
        return merged[-max_templates:]

    def _load_from_db(self):
        if self._db is None:
            return
        rows = self._db.execute(
            "SELECT speaker_id, name, is_owner, samples, embedding_blob, created_at, role, templates_blob, eres2netv2_blob "
            "FROM enrolled_speakers ORDER BY created_at, speaker_id"
        ).fetchall()
        max_num = 0
        for row in rows:
            blob = bytes(row["embedding_blob"])
            if len(blob) != 50 * 8:
                continue
            vec = np.frombuffer(blob, dtype="<f8").copy()
            templates = self._decode_templates(blob, row["templates_blob"])
            neural = bytes(row["eres2netv2_blob"] or b"")
            neural = ([vec.copy() for vec in np.frombuffer(neural, dtype="<f4").reshape(-1, EMBEDDING_DIM)]
                      if neural and len(neural) % (EMBEDDING_DIM * 4) == 0 else [])
            sid = str(row["speaker_id"])
            if sid.startswith("s") and sid[1:].isdigit():
                max_num = max(max_num, int(sid[1:]))
            self._speakers[sid] = {
                "name": str(row["name"]),
                **role_fields("owner" if row["is_owner"] else "family" if row["role"] == "family" else "guest"),
                "samples": int(row["samples"]),
                "embedding": vec,
                "templates": templates,
                "neural": neural,
                "created_at": row["created_at"],
            }
        self._next_id = max(self._next_id, max_num + 1)

    def close(self):
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _embed_clip(self, audio_bytes, sample_rate):
        pcm, rate = pcm_from_wav_or_raw(audio_bytes, sample_rate)
        return extract_embedding(pcm, rate)

    def enroll(self, name: str, pcm_samples: list[bytes], *, is_owner: bool = False,
               sample_rate: int = 16000, role=None) -> dict:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name 必须为非空字符串")
        if not pcm_samples:
            raise ValueError("至少需要一段语音")
        vectors = [self._embed_clip(clip, sample_rate) for clip in pcm_samples]
        embedding = _l2_normalize(np.mean(np.stack(vectors, axis=0), axis=0))
        neural = self._neural_embedding(pcm_samples, sample_rate) if self.models else None
        name = name.strip()
        with self._lock:
            if neural is not None:
                matched_id, _ = self._neural_match(neural, self._speakers, NEURAL_OWNER_THRESHOLD)
            else:
                best_id, similarity = self._best_match(embedding, self._speakers)
                matched_id = best_id if similarity >= MATCH_THRESHOLD else None
            named = next((sid for sid, item in self._speakers.items()
                          if name_key(item["name"]) == name_key(name)), None)
            if matched_id and named and matched_id != named:
                raise ValueError("该称呼已属于另一份声纹，请换个称呼")
            speaker_id = matched_id or named or f"s{self._next_id}"
            previous = self._speakers.get(speaker_id)
            has_owner = any(item["is_owner"] for item in self._speakers.values())
            if role is None:
                role = "owner" if is_owner else previous["role"] if previous else "guest" if has_owner else "owner"
            fields = role_fields(role)
            created_at = previous["created_at"] if previous else time.time()
            if previous and matched_id:
                templates = self._merge_templates(previous.get("templates") or [previous["embedding"]], embedding)
                embedding = _l2_normalize(embedding + previous["embedding"])
            elif previous and named and fields["is_owner"]:
                # Same owner re-enrolling on a different microphone (e.g. laptop vs robot PDM):
                # keep both device templates so either microphone matches cleanly.
                templates = self._merge_templates(previous.get("templates") or [previous["embedding"]], embedding)
            else:
                templates = [embedding.copy()]
            neural_templates = previous.get("neural", []) if previous else []
            if neural is not None:
                neural_templates = self._merge_templates(neural_templates, neural)
            if self._db is not None:
                blob = np.ascontiguousarray(embedding, dtype="<f8").tobytes()
                tpl_blob = np.ascontiguousarray(np.stack(templates, axis=0), dtype="<f8").tobytes()
                neural_blob = np.asarray(neural_templates, dtype="<f4").tobytes() if neural_templates else None
                with self._db:
                    if fields["is_owner"]:
                        self._db.execute("UPDATE enrolled_speakers SET is_owner=0, role='guest' WHERE is_owner=1")
                    self._db.execute(
                        "INSERT INTO enrolled_speakers(speaker_id, name, is_owner, samples, embedding_blob, created_at, role, templates_blob, eres2netv2_blob) "
                        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(speaker_id) DO UPDATE SET name=excluded.name, "
                        "is_owner=excluded.is_owner, samples=excluded.samples, embedding_blob=excluded.embedding_blob, "
                        "role=excluded.role, templates_blob=excluded.templates_blob, eres2netv2_blob=excluded.eres2netv2_blob",
                        (speaker_id, name, int(fields["is_owner"]), len(pcm_samples), blob, created_at, role, tpl_blob, neural_blob),
                    )
            if fields["is_owner"]:
                for item in self._speakers.values():
                    if item["is_owner"]:
                        item.update(role_fields("guest"))
            if not previous:
                self._next_id += 1
            self._speakers[speaker_id] = {
                "name": name, **fields, "samples": len(pcm_samples),
                "embedding": embedding, "templates": templates, "created_at": created_at,
                "neural": neural_templates,
            }
        return {
            "ok": True,
            "speaker_id": speaker_id,
            "name": name,
            **fields,
            "samples": len(pcm_samples),
            "updated": previous is not None,
            "matched_by": "biometric" if matched_id else "name" if named else None,
        }

    @staticmethod
    def _best_match(probe, speakers):
        def score(item):
            templates = item.get("templates") or [item["embedding"]]
            return max(float(np.dot(probe, vec)) for vec in templates)
        return max(((sid, score(item)) for sid, item in speakers.items()),
                   key=lambda match: match[1], default=("", -1.0))

    def _neural_embedding(self, clips, sample_rate):
        vectors = []
        for clip in clips:
            pcm, rate = pcm_from_wav_or_raw(clip, sample_rate)
            if rate != 16000:
                samples = np.frombuffer(pcm, dtype="<i2")
                times = np.arange(round(samples.size * 16000 / rate)) * (rate / 16000)
                pcm = np.interp(times, np.arange(samples.size), samples).astype("<i2").tobytes()
            vectors.append(self.models.embedding(pcm))
        return _l2_normalize(np.mean(vectors, axis=0))

    @staticmethod
    def _neural_match(probe, speakers, threshold):
        ranked = sorted(((max(float(np.dot(probe, v)) for v in item["neural"]), sid)
                         for sid, item in speakers.items() if item.get("neural")), reverse=True)
        if not ranked:
            return None, 0.0
        score, sid = ranked[0]
        if not np.isfinite(score) or score < threshold or (len(ranked) > 1 and score - ranked[1][0] < NEURAL_MARGIN):
            return None, score
        return sid, score

    @property
    def neural_owner_ready(self):
        with self._lock:
            return bool(self.models and any(item["is_owner"] and item.get("neural")
                                            for item in self._speakers.values()))

    def separate_owner(self, pcm_bytes):
        """Return an isolated verified owner clip, or None for a single-source turn."""
        if not self.neural_owner_ready or not self.models.can_separate:
            return None
        tracks = self.models.separate(pcm_bytes)
        if len(tracks) != 2 or not all(np.isfinite(track).all() for track in tracks):
            return None
        levels = [float(np.std(track)) for track in tracks]
        if not max(levels) or min(levels) < .16 * max(levels):
            return None

        source_level = float(np.std(np.frombuffer(pcm_bytes, dtype="<i2"))) / 32768
        normalized_level = max(.025, min(.12, source_level))
        accepted = []
        for track, level in zip(tracks, levels):
            samples = np.clip(track * (normalized_level / level), -1, 32767 / 32768)
            clip = (samples * 32768).astype("<i2").tobytes()
            try:
                gate = self.check_study_gate(clip, study_mode=True, neural_only=True)
            except ValueError:
                continue
            if gate["allowed"] and gate["is_owner"]:
                accepted.append((clip, gate))
        accepted.sort(key=lambda candidate: candidate[1]["similarity"], reverse=True)
        if accepted and (len(accepted) == 1 or accepted[0][1]["similarity"] - accepted[1][1]["similarity"] >= NEURAL_MARGIN):
            return accepted[0]
        return b"", {**role_fields(), "recognized": False, "speaker_id": "", "name": "未确认的声音",
                     "similarity": 0.0, "allowed": False, "reason": "overlapping_speakers",
                     "reply": "我听到了几个人在说话，还没确认哪一句是主人说的。"}

    def profile_id(self, speaker_id):
        with self._lock:
            item = self._speakers.get(speaker_id)
            if item is None:
                return None
            # IDs like s1 can be reused after deletion and restart. Scope memories to the enrollment.
            token = hashlib.sha256(f'{speaker_id}:{item["created_at"]}'.encode()).hexdigest()[:16]
            return "voice_" + token.translate(str.maketrans("0123456789", "ghijklmnop"))

    def identify(self, pcm_bytes: bytes, *, sample_rate: int = 16000, threshold: float = MATCH_THRESHOLD,
                 owner_check=False, neural_only=False) -> dict:
        # Enrollment may change on the HTTP loop while a live worker computes MFCCs.
        with self._lock:
            speakers = {sid: item.copy() for sid, item in self._speakers.items()}
        has_owner = any(item["is_owner"] for item in speakers.values())
        unknown = {
            "recognized": False,
            "speaker_id": "",
            "name": "陌生声音",
            **role_fields(),
            "similarity": 0.0,
            "has_owner": has_owner,
        }
        if not speakers:
            return unknown
        best_id = None
        if self.models and any(item.get("neural") for item in speakers.values()):
            neural_threshold = NEURAL_OWNER_THRESHOLD if owner_check else NEURAL_MATCH_THRESHOLD
            try:
                best_id, unknown["similarity"] = self._neural_match(
                    self._neural_embedding([pcm_bytes], sample_rate), speakers, neural_threshold)
            except ValueError:
                if neural_only:
                    raise
        if not best_id and not neural_only:
            remaining = {sid: item for sid, item in speakers.items() if not (self.models and item.get("neural"))}
            if remaining:
                sid, score = self._best_match(self._embed_clip(pcm_bytes, sample_rate), remaining)
                if score >= float(threshold):
                    best_id, unknown["similarity"] = sid, score
                elif not unknown["similarity"]:
                    unknown["similarity"] = score
        if not best_id:
            return unknown
        best = speakers[best_id]
        return {
            "recognized": True,
            "speaker_id": best_id,
            "name": best["name"],
            **role_fields(best["role"]),
            "similarity": unknown["similarity"],
            "has_owner": has_owner,
        }

    def check_study_gate(self, pcm_bytes: bytes, *, study_mode: bool, sample_rate: int = 16000,
                         threshold: float = MATCH_THRESHOLD, neural_only=False) -> dict:
        heard = self.identify(pcm_bytes, sample_rate=sample_rate, threshold=threshold,
                              owner_check=study_mode, neural_only=neural_only)
        if not study_mode or not heard["has_owner"]:
            return {**heard, "allowed": True}
        if heard["is_owner"]:
            return {**heard, "allowed": True}
        return {
            **heard,
            "allowed": False,
            "reason": "non_owner_in_study_mode",
            "reply": "专注学习模式已开启，我现在只听主人说话哦！",
        }

    def list_speakers(self) -> list[dict]:
        with self._lock:
            return [
                {
                    "speaker_id": speaker_id,
                    "name": item["name"],
                    **role_fields(item["role"]),
                    "samples": int(item["samples"]),
                    **({"neural_ready": bool(item.get("neural"))} if self.models else {}),
                }
                for speaker_id, item in self._speakers.items()
            ]

    def rename_owner(self, name):
        with self._lock:
            owners = [item for item in self._speakers.values() if item['is_owner']]
            if not any(item['name'] != name for item in owners):
                return
            if self._db is not None:
                with self._db:
                    self._db.execute('UPDATE enrolled_speakers SET name=? WHERE is_owner=1', (name,))
            for owner in owners:
                owner['name'] = name

    def rename_speaker(self, speaker_id, name):
        with self._lock:
            speaker = self._speakers.get(speaker_id)
            if speaker is None:
                return
            if any(sid != speaker_id and name_key(other["name"]) == name_key(name)
                   for sid, other in self._speakers.items()):
                raise ValueError("该称呼已属于另一份声纹，请换个称呼")
            if self._db is not None:
                with self._db:
                    self._db.execute("UPDATE enrolled_speakers SET name=? WHERE speaker_id=?", (name, speaker_id))
            speaker["name"] = name

    def delete_speaker(self, speaker_id=None) -> dict:
        with self._lock:
            if speaker_id is None:
                removed = len(self._speakers)
                self._speakers.clear()
                if self._db is not None:
                    with self._db:
                        self._db.execute("DELETE FROM enrolled_speakers")
                return {"ok": True, "removed": removed}
            if speaker_id not in self._speakers:
                return {"ok": False, "removed": 0}
            del self._speakers[speaker_id]
            if self._db is not None:
                with self._db:
                    self._db.execute("DELETE FROM enrolled_speakers WHERE speaker_id=?", (speaker_id,))
            return {"ok": True, "removed": 1}
