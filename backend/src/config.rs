//! Runtime configuration, mirroring the values used by the Python service
//! (`app/config.py`).

use std::path::{Path, PathBuf};
use std::time::Duration;

pub const SAMPLE_RATE: usize = 16_000;
/// NeMo fbank input dimension (sherpa-onnx `feature_dim`).
pub const FEATURE_DIM: usize = 80;
/// Default ONNX Runtime thread count (was 2 in Python).
pub const NUM_THREADS: usize = 2;

/// Long-audio chunking, identical to `app/config.py`.
pub const CHUNK_SECONDS: f32 = 30.0;
pub const CHUNK_OVERLAP_SECONDS: f32 = 0.5;
pub const CHUNK_MAX_SECONDS: f32 = 30.0;

/// Vocab id of `<blk>` (last line of tokens.txt).
pub const BLANK_ID: i64 = 1024;

#[derive(Debug, Clone)]
pub struct Config {
    pub encoder_path: PathBuf,
    pub decoder_path: PathBuf,
    pub joiner_path: PathBuf,
    pub tokens_path: PathBuf,
    pub num_threads: usize,
    pub ffmpeg: PathBuf,
    /// Selection strategy for fbank post-normalization (used during parity
    /// calibration; `per_feature` matches sherpa-onnx).
    pub fbank_normalize: FbankNormalize,
    /// Timeout for a single ffmpeg conversion.
    pub ffmpeg_timeout: Duration,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FbankNormalize {
    /// No per-utterance normalization.
    None,
    /// Subtract per-dimension mean over the whole utterance.
    MeanOnly,
    /// Subtract per-dimension mean and divide by the per-dimension
    /// standard deviation (sherpa-onnx / kaldifeat "per feature").
    PerFeature,
}

impl Default for Config {
    fn default() -> Self {
        let base = default_model_dir();
        Self {
            encoder_path: base.join("encoder.int8.onnx"),
            decoder_path: base.join("decoder.int8.onnx"),
            joiner_path: base.join("joiner.int8.onnx"),
            tokens_path: base.join("tokens.txt"),
            num_threads: NUM_THREADS,
            ffmpeg: PathBuf::from("ffmpeg"),
            fbank_normalize: FbankNormalize::PerFeature,
            ffmpeg_timeout: Duration::from_secs(300),
        }
    }
}

impl Config {
    pub fn from_env() -> Self {
        let mut c = Config::default();
        if let Ok(dir) = std::env::var("SHENAVA_MODEL_DIR") {
            let dir = PathBuf::from(dir);
            c.encoder_path = dir.join("encoder.int8.onnx");
            c.decoder_path = dir.join("decoder.int8.onnx");
            c.joiner_path = dir.join("joiner.int8.onnx");
            c.tokens_path = dir.join("tokens.txt");
        }
        if let Ok(v) = std::env::var("ASR_NUM_THREADS") {
            if let Ok(n) = v.parse() {
                c.num_threads = n;
            }
        }
        if let Ok(v) = std::env::var("FBANK_NORMALIZE") {
            c.fbank_normalize = match v.to_ascii_lowercase().as_str() {
                "none" | "no" | "0" => FbankNormalize::None,
                "mean" | "mean_only" => FbankNormalize::MeanOnly,
                "per_feature" | "perfeat" | "per" | "cmvn" => FbankNormalize::PerFeature,
                _ => c.fbank_normalize,
            };
        }
        if let Ok(p) = std::env::var("FFMPEG") {
            c.ffmpeg = PathBuf::from(p);
        }
        c
    }

    pub fn validate(&self) -> anyhow::Result<()> {
        use anyhow::bail;
        for p in [
            &self.encoder_path,
            &self.decoder_path,
            &self.joiner_path,
            &self.tokens_path,
        ] {
            if !p.exists() {
                bail!("model artefact not found: {}", p.display());
            }
        }
        Ok(())
    }
}

fn default_model_dir() -> PathBuf {
    if let Ok(dir) = std::env::var("SHENAVA_MODEL_DIR") {
        return PathBuf::from(dir);
    }
    // <repo>/nemo-dependency/shenava-koochik-v1.5
    match std::env::var("CARGO_MANIFEST_DIR") {
        Ok(manifest) => Path::new(&manifest)
            .parent()
            .unwrap_or_else(|| Path::new("."))
            .join("nemo-dependency")
            .join("shenava-koochik-v1.5"),
        Err(_) => PathBuf::from("nemo-dependency/shenava-koochik-v1.5"),
    }
}
