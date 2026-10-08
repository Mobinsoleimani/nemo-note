import io
import logging

import numpy as np
import soundfile as sf
import sherpa_onnx

from . import config

logger = logging.getLogger(__name__)


class ShenavaASRService:
    def __init__(self):
        logger.info(f"Loading Shenava model from {config.MODEL_DIR}...")
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=config.ENCODER_PATH,
            decoder=config.DECODER_PATH,
            joiner=config.JOINER_PATH,
            tokens=config.TOKENS_PATH,
            num_threads=config.NUM_THREADS,
            sample_rate=config.SAMPLE_RATE,
            feature_dim=config.FEATURE_DIM,
            decoding_method=config.DECODING_METHOD,
            model_type=config.MODEL_TYPE,
        )
        logger.info("Shenava model loaded successfully.")

    def transcribe_file(self, path: str) -> tuple:
        waveform, sr = sf.read(path, dtype="float32")
        return self._decode(waveform, sr)

    def transcribe_bytes(self, data: bytes) -> tuple:
        waveform, sr = sf.read(io.BytesIO(data), dtype="float32")
        return self._decode(waveform, sr)

    def _decode(self, waveform: np.ndarray, sr: int) -> tuple:

        if waveform.size == 0:
            return "", 0.0, [], 0.0

        # Mono conversion
        if waveform.ndim > 1:
            waveform = waveform[:, 0]

        # Sample rate check (no resample for now; the caller should send 16kHz)
        if sr != config.SAMPLE_RATE:
            logger.warning(
                f"Sample rate mismatch: got {sr}, expected {config.SAMPLE_RATE}. "
                f"Results may be degraded. Please resample to 16kHz."
            )

        duration_sec = len(waveform) / sr

        stream = self.recognizer.create_stream()
        stream.accept_waveform(sr, waveform)
        self.recognizer.decode_stream(stream)

        text = stream.result.text or ""
        # sherpa-onnx does not expose per-token or overall confidence for offline transducer.
        confidence = 0.0
        tokens = []

        return text, confidence, tokens, duration_sec