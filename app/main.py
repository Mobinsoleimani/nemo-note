import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, HTTPException, UploadFile

from .asr_service import ShenavaASRService
from .schemas import HealthResponse, SrResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):

    logger.info("Starting up: loading ASR model...")
    app.state.asr = ShenavaASRService()
    logger.info("ASR service is ready.")
    yield
    logger.info("Shutting down: releasing ASR model...")
    app.state.asr = None


app = FastAPI(
    title="Shenava ASR Service",
    description="CPU-based Persian ASR using Shenava v1.5 + sherpa-onnx",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/")
def root():
    return {"message": "Shenava ASR Service is running. Visit /docs for the API."}


@app.get("/health", response_model=HealthResponse)
def health():
    return HealthResponse(
        status="ok",
        model_loaded=app.state.asr is not None,
    )


@app.post("/recognize", response_model=SrResponse)
async def recognize(data: UploadFile = File(...)):
    t0 = time.perf_counter()

    # --- Validation ---
    if not data.filename:
        raise HTTPException(status_code=400, detail="No filename provided")

    if not data.filename.lower().endswith(".wav"):
        raise HTTPException(status_code=400, detail="Only WAV files are supported")

    audio_bytes = await data.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file")

    if app.state.asr is None:
        raise HTTPException(status_code=503, detail="ASR model not loaded")

    # --- Inference ---
    try:
        text, confidence, tokens, duration_sec = app.state.asr.transcribe_bytes(audio_bytes)
    except Exception as e:
        logger.exception("Transcription failed")
        raise HTTPException(status_code=500, detail=f"Transcription failed: {e}")

    # --- Metrics ---
    total_ms = (time.perf_counter() - t0) * 1000
    rtf = (total_ms / 1000) / duration_sec if duration_sec > 0 else 0.0

    logger.info(
        f"Dur: {duration_sec:.2f}s | Latency: {total_ms:.1f}ms | "
        f"RTF: {rtf:.4f} | Conf: {confidence:.2f} | Text: {text}"
    )

    return SrResponse(
        text=text,
        confidence=confidence,
        latency_ms=round(total_ms, 2),
        duration_sec=round(duration_sec, 2),
        rtf=round(rtf, 4),
        tokens=tokens,
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("src.server:app", host="0.0.0.0", port=8000, workers=1)