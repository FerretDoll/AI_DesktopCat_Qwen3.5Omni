"""Local neural speaker embeddings and two-speaker waveform separation."""

from importlib.util import find_spec
from pathlib import Path
from threading import Lock

import numpy as np

SPEAKER_RATE = 16000
EMBEDDING_DIM = 192
MODEL_DIRECTORY = Path(__file__).resolve().parents[1] / ".models" / "voiceprint"
SPEAKER_MODEL = "eres2netv2-zh.onnx"
SEPARATION_MODEL = "convtasnet-16k.onnx"


class SpeakerModels:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = Lock()
        self.extractor = None
        self.separator = None

    @classmethod
    def installed(cls, directory=MODEL_DIRECTORY):
        directory = Path(directory)
        if (directory / SPEAKER_MODEL).is_file() and find_spec("sherpa_onnx"):
            return cls(directory)
        return None

    @property
    def can_separate(self):
        return (self.directory / SEPARATION_MODEL).is_file() and find_spec("onnxruntime") is not None

    def embedding(self, pcm):
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        frame = SPEAKER_RATE // 50
        frames = samples[:samples.size // frame * frame].reshape(-1, frame)
        if frames.size == 0:
            raise ValueError("语音太短，无法核验说话人")
        rms = np.std(frames, axis=1)
        voiced = np.flatnonzero(rms >= max(.003, float(np.percentile(rms, 95)) * .10))
        if voiced.size < 17:
            raise ValueError("语音太短，无法核验说话人")
        start = max(0, (voiced[0] - 3) * frame)
        end = (voiced[-1] + 4) * frame
        with self.lock:
            if self.extractor is None:
                import sherpa_onnx

                config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(self.directory / SPEAKER_MODEL), num_threads=2, provider="cpu")
                self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        stream = self.extractor.create_stream()
        stream.accept_waveform(SPEAKER_RATE, samples[start:end])
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            raise ValueError("语音太短，无法核验说话人")
        embedding = np.asarray(self.extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(embedding))
        if embedding.shape != (EMBEDDING_DIM,) or not np.isfinite(norm) or norm < 1e-6:
            raise ValueError("无法提取有效的说话人声纹")
        return embedding / norm

    def separate(self, pcm):
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        if not self.can_separate or samples.size < SPEAKER_RATE // 2:
            return ()
        with self.lock:
            if self.separator is None:
                import onnxruntime

                config = onnxruntime.SessionOptions()
                config.intra_op_num_threads = 2
                config.inter_op_num_threads = 1
                self.separator = onnxruntime.InferenceSession(
                    str(self.directory / SEPARATION_MODEL), sess_options=config, providers=["CPUExecutionProvider"])
        padded = np.pad(samples, (0, max(0, SPEAKER_RATE - samples.size)))
        tracks, = self.separator.run(["tracks"], {"mix": padded[None, None]})
        return tuple(np.asarray(track[:samples.size], dtype=np.float32) for track in tracks[0])
