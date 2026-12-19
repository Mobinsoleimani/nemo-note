#!/usr/bin/env python3
"""End-to-end self-test with the REAL Shenava model (no server needed).

Usage:
  python scripts/selftest.py                     # synthesize a sample & run
  python scripts/selftest.py --file rec.wav      # transcribe a real recording
  python scripts/selftest.py --long 45           # stress-test: 45-minute file

Verifies: model load -> audio decode -> VAD -> windowed ASR -> transcript
artifacts, prints RTF/segment stats and the NotebookLM auth state.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))


def _speech_like(seconds: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * 16000)
    t = np.arange(n) / 16000
    env = 0.5 + 0.5 * np.sign(np.sin(2 * np.pi * 2.5 * t))
    return (rng.standard_normal(n) * 0.25 * env).astype(np.float32)


def synthesize_sample() -> Path:
    """~40 s of speech-like bursts + pauses (exercises VAD + windowing)."""
    from app import config

    parts = []
    rng = np.random.default_rng(42)
    for i in range(6):
        parts.append(_speech_like(float(rng.uniform(4, 9)), seed=i))
        parts.append(np.zeros(int(rng.uniform(0.6, 2.0) * 16000), dtype=np.float32))
    wav = np.concatenate(parts)
    out = config.OUTPUT_DIR / "selftest_source.wav"
    import soundfile as sf

    sf.write(out, wav, 16000)
    return out


def synthesize_long(minutes: float) -> Path:
    """Loop the sample until it reaches ``minutes`` — exercises long-file chunking."""
    from app import config

    base = synthesize_sample()
    import soundfile as sf

    wav, sr = sf.read(base, dtype="float32")
    target = int(minutes * 60 * sr)
    reps = int(np.ceil(target / len(wav)))
    long_wav = np.tile(wav, reps)[:target]
    out = config.OUTPUT_DIR / f"selftest_long_{int(minutes)}min.wav"
    sf.write(out, long_wav, sr)
    return out


def find_default_sample() -> Path | None:
    for cand in (
        BASE_DIR / "output" / "selftest_source.wav",
        Path.home() / "Downloads" / "test.wav",
    ):
        if cand.is_file():
            return cand
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--file", help="path to a real recording to transcribe")
    ap.add_argument("--long", type=float, metavar="MINUTES", help="synthesize a looped N-minute file")
    ap.add_argument("--keep", action="store_true", help="keep synthesized source files")
    args = ap.parse_args()

    from app import config
    from app.audio_io import ensure_target_rate, load_audio
    from app.asr_service import ShenavaASRService
    from app.transcript import Meta, build_paragraphs, save_outputs

    if args.file:
        src = Path(args.file)
        synthesized = False
    elif args.long:
        src = synthesize_long(args.long)
        synthesized = True
    else:
        src = find_default_sample() or synthesize_sample()
        synthesized = src.name.startswith("selftest")

    if not src.is_file():
        print(f"[X] source audio not found: {src}")
        return 1

    print(f"source : {src}")
    service = ShenavaASRService()

    wav, sr = load_audio(src)
    wav, sr = ensure_target_rate(wav, sr)
    duration = len(wav) / sr
    print(f"audio  : {duration:.1f}s @ {sr} Hz")

    last_pct = -1.0

    def progress(frac: float, stage: str) -> None:
        nonlocal last_pct
        pct = int(frac * 20) * 5
        if pct != last_pct:
            last_pct = pct
            print(f"  [{pct:3d}%] {stage}", flush=True)

    t0 = time.perf_counter()
    result = service.transcribe(wav, sr, progress=progress)
    dt = time.perf_counter() - t0

    rtf = dt / duration if duration else 0.0
    print(f"\nduration : {duration:.1f}s")
    print(f"process  : {dt:.1f}s  (RTF {rtf:.3f})")
    print(f"windows  : {result.window_count}")
    print(f"segments : {len(result.segments)}")
    print(f"text     : {result.text[:300]}{'...' if len(result.text) > 300 else ''}")

    out_dir = config.OUTPUT_DIR / "selftest"
    meta = Meta(title="selftest", source_name=src.name, duration_sec=duration)
    paragraphs = build_paragraphs(result.segments)
    files = save_outputs(out_dir, paragraphs, result.segments, meta, {"rtf": round(rtf, 3)})
    print("artifacts:", ", ".join(p.name for p in files.values()))

    from app.notebooklm_client import NotebookLM

    info = NotebookLM().auth_info()
    print(f"notebooklm: cli_found={info['cli_found']} authenticated={info['authenticated']}")

    if synthesized and not args.keep:
        src.unlink(missing_ok=True)

    ok = dt > 0 and result.window_count >= 1
    try:
        import resource

        peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        print(f"peak RSS : {peak_mb:.0f} MB")
    except Exception:
        pass
    print("\nSELFTEST:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())