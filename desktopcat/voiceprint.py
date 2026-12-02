"""Offline voiceprint and an owner-only study-mode gate.

Features are computed in memory from 16-bit PCM. Raw audio is never written
to disk.
"""

import io
import wave

import numpy as np

SHORT_SPEECH = "说话时间太短，请对着麦克风说满 2 秒"
N_MELS = 26
N_MFCC = 16
MEL_MIN_HZ = 80.0
MEL_MAX_HZ = 7600.0
FRAME_S = 0.025
HOP_S = 0.010
MIN_VOICED_S = 0.25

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
    frame_len = int(round(FRAME_S * sample_rate))
    hop = int(round(HOP_S * sample_rate))
    if frame_len < 8 or hop < 1 or samples.size < frame_len:
        raise ValueError(SHORT_SPEECH)

    frames = _frame_view(samples, frame_len, hop)
    energy = np.mean(frames * frames, axis=1)
    peak = float(energy.max()) if energy.size else 0.0
    threshold = max(1e-5, 0.06 * peak)
    voiced = frames[energy >= threshold]
    voiced_s = voiced.shape[0] * hop / float(sample_rate)
    if voiced_s < MIN_VOICED_S:
        raise ValueError(SHORT_SPEECH)

    window = np.hamming(frame_len).astype(np.float64)
    power = np.abs(np.fft.rfft(voiced * window, axis=1)) ** 2
    bank = _mel_filterbank(sample_rate, frame_len)
    mel = np.maximum(power @ bank.T, 1e-10)
    # Log mel energy. The per-frame mean is an overall gain (and DCT-II C0);
    # removing it keeps the 16 coefficients about timbre instead of loudness.
    log_mel = np.log(mel)
    log_mel -= log_mel.mean(axis=1, keepdims=True)
    mfcc = log_mel @ _dct_matrix().T

    mfcc_mean = mfcc.mean(axis=0)
    mfcc_std = mfcc.std(axis=0)
    if mfcc.shape[0] >= 3:
        delta = (mfcc[2:] - mfcc[:-2]) * 0.5
        delta_mean = delta.mean(axis=0)
    elif mfcc.shape[0] == 2:
        delta_mean = mfcc[1] - mfcc[0]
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
    """In-memory speaker enroll, cosine identify, and study-mode owner gate."""

    def __init__(self):
        self._speakers = {}
        self._next_id = 1

    def _embed_clip(self, audio_bytes, sample_rate):
        pcm, rate = pcm_from_wav_or_raw(audio_bytes, sample_rate)
        return extract_embedding(pcm, rate)

    def enroll(self, name: str, pcm_samples: list[bytes], *, is_owner: bool = False, sample_rate: int = 16000) -> dict:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name 必须为非空字符串")
        if not pcm_samples:
            raise ValueError("至少需要一段语音")
        vectors = [self._embed_clip(clip, sample_rate) for clip in pcm_samples]
        embedding = _l2_normalize(np.mean(np.stack(vectors, axis=0), axis=0))
        name = name.strip()
        has_owner = any(item["is_owner"] for item in self._speakers.values())
        make_owner = bool(is_owner) or not has_owner
        if make_owner:
            for item in self._speakers.values():
                item["is_owner"] = False
        speaker_id = f"s{self._next_id}"
        self._next_id += 1
        self._speakers[speaker_id] = {
            "name": name,
            "is_owner": make_owner,
            "samples": len(pcm_samples),
            "embedding": embedding,
        }
        return {
            "ok": True,
            "speaker_id": speaker_id,
            "name": name,
            "is_owner": make_owner,
            "samples": len(pcm_samples),
        }

    def identify(self, pcm_bytes: bytes, *, sample_rate: int = 16000, threshold: float = 0.78) -> dict:
        # Enrollment may change on the HTTP loop while a live worker computes MFCCs.
        speakers = {sid: item.copy() for sid, item in self._speakers.copy().items()}
        has_owner = any(item["is_owner"] for item in speakers.values())
        unknown = {
            "recognized": False,
            "speaker_id": "",
            "name": "陌生声音",
            "is_owner": False,
            "similarity": 0.0,
            "has_owner": has_owner,
        }
        if not speakers:
            return unknown
        probe = self._embed_clip(pcm_bytes, sample_rate)
        best_id = ""
        best_score = -1.0
        for speaker_id, item in speakers.items():
            score = float(np.dot(probe, item["embedding"]))
            if score > best_score:
                best_id = speaker_id
                best_score = score
        best = speakers[best_id]
        recognized = best_score >= float(threshold)
        if not recognized:
            unknown["similarity"] = best_score
            return unknown
        return {
            "recognized": True,
            "speaker_id": best_id,
            "name": best["name"],
            "is_owner": bool(best["is_owner"]),
            "similarity": best_score,
            "has_owner": has_owner,
        }

    def check_study_gate(self, pcm_bytes: bytes, *, study_mode: bool, sample_rate: int = 16000,
                         threshold: float = 0.78) -> dict:
        heard = self.identify(pcm_bytes, sample_rate=sample_rate, threshold=threshold)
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
        return [
            {
                "speaker_id": speaker_id,
                "name": item["name"],
                "is_owner": bool(item["is_owner"]),
                "samples": int(item["samples"]),
            }
            for speaker_id, item in self._speakers.items()
        ]

    def delete_speaker(self, speaker_id=None) -> dict:
        if speaker_id is None:
            removed = len(self._speakers)
            self._speakers.clear()
            return {"ok": True, "removed": removed}
        if speaker_id not in self._speakers:
            return {"ok": False, "removed": 0}
        del self._speakers[speaker_id]
        return {"ok": True, "removed": 1}
