import os
from pathlib import Path
BASE_DIR = Path(__file__).resolve().parent.parent
MODEL_DIR = Path(
    os.environ.get(
        "SHENAVA_MODEL_DIR",
        BASE_DIR / "nemo-dependency" / "shenava-koochik-v1.5",
    )
)

ENCODER_PATH = str(MODEL_DIR / "encoder.int8.onnx")
DECODER_PATH = str(MODEL_DIR / "decoder.onnx")
JOINER_PATH = str(MODEL_DIR / "joiner.int8.onnx")
TOKENS_PATH = str(MODEL_DIR / "tokens.txt")

OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)
SAMPLE_RATE = 16000
FEATURE_DIM = 80
NUM_THREADS = int(os.environ.get("ASR_NUM_THREADS", 2))
MODEL_TYPE = "nemo_transducer"
DECODING_METHOD = "greedy_search"