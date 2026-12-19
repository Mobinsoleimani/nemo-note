//! ONNX Runtime inference for Shenava (NeMo RNN-T transducer):
//! encoder -> greedy transducer decode (prednet + joiner) -> text.
//!
//! Long files are decoded in 30 s chunks with 0.5 s overlap, mirroring
//! `_decode_chunked` in the Python service.
//!
//! Decode "params" (fbank conventions + prednet state order + initial
//! prediction token) are plain values so `--calibrate` can sweep them.

use std::path::Path;
use std::sync::Arc;

use ndarray::{s, Array1, Array2, Array3, ArrayD, Axis};
use ort::session::{builder::GraphOptimizationLevel, Session};
use ort::session::SessionOutputs;

use crate::config::{Config, FbankNormalize};
use crate::fbank::{Fbank, FbankOptions};
use crate::tokens::Tokens;

pub struct Decoded {
    pub text: String,
    /// Emitted token ids in order.
    pub token_ids: Vec<i64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StateOrder {
    /// states.1 = h, onnx::LSTM_3 = c
    HC,
    /// states.1 = c, onnx::LSTM_3 = h
    CH,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InitToken {
    Unk,
    Blank,
}

#[derive(Debug, Clone)]
pub struct DecodeParams {
    pub fbank: FbankOptions,
    pub state_order: StateOrder,
    pub init_token: InitToken,
}

impl DecodeParams {
    /// Defaults for calibration sweeps; deterministic, no env involvement.
    pub fn sweep_base(normalize: Option<FbankNormalize>) -> Self {
        Self {
            fbank: FbankOptions::calibrate_default(normalize),
            state_order: StateOrder::HC,
            init_token: InitToken::Blank,
        }
    }

    pub fn describe(&self) -> String {
        let mel = match self.fbank.mel_norm {
            crate::fbank::MelNorm::None => "mel:None",
            crate::fbank::MelNorm::RowSum2 => "mel:RowSum2",
            crate::fbank::MelNorm::Slaney => "mel:Slaney",
        };
        let bin = match self.fbank.bin_scale {
            crate::fbank::BinScale::Halve => "bin:Halve",
            crate::fbank::BinScale::None => "bin:None",
        };
        let low = if self.fbank.low_freq == 0.0 { "low:0" } else { "low:20" };
        let log = match self.fbank.log_floor {
            crate::fbank::LogFloor::None => "log:None",
            crate::fbank::LogFloor::Eps10 => "log:Eps10",
            crate::fbank::LogFloor::Eps30 => "log:Eps30",
        };
        let norm = match self.fbank.normalize {
            Some(FbankNormalize::None) => "norm:none",
            Some(FbankNormalize::MeanOnly) => "norm:mean",
            Some(FbankNormalize::PerFeature) => "norm:perfeat",
            None => "norm:off",
        };
        let state = match self.state_order {
            StateOrder::HC => "state:hc",
            StateOrder::CH => "state:ch",
        };
        let init = match self.init_token {
            InitToken::Unk => "init:unk",
            InitToken::Blank => "init:blank",
        };
        format!("{mel}/{bin}/{low}/{log}/{norm}/{state}/{init}")
    }
}

pub struct Asr {
    tokens: Arc<Tokens>,
    encoder: Session,
    decoder: Session,
    joiner: Session,
    /// Default parameter set (from env & config) used by `transcribe`.
    params: std::sync::RwLock<DecodeParams>,
}

impl Asr {
    pub fn load(config: &Config) -> anyhow::Result<Self> {
        let tokens = Arc::new(Tokens::load(&config.tokens_path)?);
        tracing::info!(
            "tokens: {} (last id {})",
            tokens.len(),
            tokens.len() - 1
        );

        let encoder = load_session(&config.encoder_path, config.num_threads)?;
        tracing::info!("encoder loaded: {}", config.encoder_path.display());
        let decoder = load_session(&config.decoder_path, config.num_threads)?;
        tracing::info!("decoder loaded: {}", config.decoder_path.display());
        let joiner = load_session(&config.joiner_path, config.num_threads)?;
        tracing::info!("joiner loaded: {}", config.joiner_path.display());

        let mut params = DecodeParams::sweep_base(Some(config.fbank_normalize));

        if std::env::var("FBANK_KNOBS").is_ok() {
            apply_knobs(&mut params.fbank, &std::env::var("FBANK_KNOBS").unwrap());
        }
        if let Ok(k) = std::env::var("FBANK_LOW") {
            if let Ok(v) = k.parse::<f32>() {
                params.fbank.low_freq = v;
            }
        }
        if let Ok(k) = std::env::var("FBANK_MEL") {
            params.fbank.mel_norm = match k.as_str() {
                "none" => crate::fbank::MelNorm::None,
                "slaney" => crate::fbank::MelNorm::Slaney,
                _ => crate::fbank::MelNorm::RowSum2,
            };
        }
        if let Ok(k) = std::env::var("FBANK_BIN") {
            params.fbank.bin_scale = match k.as_str() {
                "none" => crate::fbank::BinScale::None,
                _ => crate::fbank::BinScale::Halve,
            };
        }
        if let Ok(k) = std::env::var("FBANK_LOG") {
            params.fbank.log_floor = match k.as_str() {
                "eps10" => crate::fbank::LogFloor::Eps10,
                "eps30" => crate::fbank::LogFloor::Eps30,
                _ => crate::fbank::LogFloor::None,
            };
        }
        if let Ok(k) = std::env::var("ASR_STATE_ORDER") {
            params.state_order = match k.to_ascii_lowercase().as_str() {
                "ch" => StateOrder::CH,
                _ => StateOrder::HC,
            };
        }
        if let Ok(k) = std::env::var("ASR_INIT_TOKEN") {
            params.init_token = match k.to_ascii_lowercase().as_str() {
                "unk" | "0" => InitToken::Unk,
                _ => InitToken::Blank,
            };
        }

        Ok(Self {
            tokens,
            encoder,
            decoder,
            joiner,
            params: std::sync::RwLock::new(params),
        })
    }

    pub fn params(&self) -> DecodeParams {
        self.params.read().unwrap().clone()
    }

    pub fn set_params(&self, p: DecodeParams) {
        *self.params.write().unwrap() = p;
    }

    pub fn blank_id(&self) -> i64 {
        (self.tokens.len() - 1) as i64
    }

    /// Decode one continuous waveform at the service sample rate using the
    /// default params (mirrors the Python transcribe path incl. chunking).
    pub fn transcribe(&self, samples: &[f32]) -> anyhow::Result<Decoded> {
        let p = self.params();
        self.transcribe_with(samples, &p)
    }

    pub fn transcribe_with(&self, samples: &[f32], p: &DecodeParams) -> anyhow::Result<Decoded> {
        if samples.is_empty() {
            return Ok(Decoded {
                text: String::new(),
                token_ids: vec![],
            });
        }
        let max_samples =
            (crate::config::CHUNK_MAX_SECONDS * crate::config::SAMPLE_RATE as f32) as usize;
        if samples.len() <= max_samples {
            self.decode_single_with(samples, p)
        } else {
            self.decode_chunked_with(samples, p)
        }
    }

    pub fn decode_single_with(&self, samples: &[f32], p: &DecodeParams) -> anyhow::Result<Decoded> {
        if samples.is_empty() {
            return Ok(Decoded {
                text: String::new(),
                token_ids: vec![],
            });
        }
        let mut fbank = Fbank::new(p.fbank.clone(), crate::config::SAMPLE_RATE);
        let feats = fbank.compute(samples);
        if feats.dim().0 == 0 {
            return Ok(Decoded {
                text: String::new(),
                token_ids: vec![],
            });
        }
        let token_ids = self.greedy_feats(feats, p)?;
        let text = self.tokens_to_text(&token_ids);
        Ok(Decoded { text, token_ids })
    }

    /// Full greedy transducer decoding of precomputed fbank features.
    fn greedy_feats(&self, feats: Array2<f32>, p: &DecodeParams) -> anyhow::Result<Vec<i64>> {
        let (t_rows, mel) = feats.dim();
        if t_rows == 0 {
            return Ok(vec![]);
        }
        debug_assert_eq!(mel, crate::config::FEATURE_DIM);

        let csrf = crate::config::SAMPLE_RATE;

        // encoder input: channel-first [1, 80, T]
        let enc_in = feats.t().into_owned().insert_axis(Axis(0));
        let lengths = Array1::<i64>::from_vec(vec![t_rows as i64]);
        let outputs = self.encoder.run(ort::inputs![
            "audio_signal" => enc_in,
            "length" => lengths,
        ])?;

        let enc_out = extract_f32(&outputs, "outputs")?;
        let mut enc = enc_out.into_dimensionality::<ndarray::Ix3>()?.into_owned();
        if let Ok(len_v) = extract_i64(&outputs, "encoded_lengths") {
            if let Some(max_len) = len_v.iter().cloned().max() {
                let tl = (max_len.max(0) as usize).min(enc.dim().2);
                let _ = csrf;
                if tl < enc.dim().2 {
                    enc = enc.slice(s![.., .., 0..tl]).into_owned();
                }
            }
        }
        let t_enc = enc.dim().2;

        let blank = self.blank_id();
        let mut prev_token: i64 = match p.init_token {
            InitToken::Unk => 0,
            InitToken::Blank => blank,
        };

        let mut h = Array3::<f32>::zeros((1, 1, 640));
        let mut c = Array3::<f32>::zeros((1, 1, 640));

        let mut emitted: Vec<i64> = Vec::new();

        for t in 0..t_enc {
            let frame: Vec<f32> = enc.slice(s![0, .., t]).to_vec();
            let enc_frame = Array3::from_shape_vec((1, 512, 1), frame)?;

            let mut emits = 0;
            loop {
                let (h_in, c_in) = match p.state_order {
                    StateOrder::HC => (h.clone(), c.clone()),
                    StateOrder::CH => (c.clone(), h.clone()),
                };

                let targets = Array2::<i32>::from_shape_vec((1, 1), vec![prev_token as i32])?;
                let target_length = Array1::<i32>::from_vec(vec![1]);
                let dec_outputs = self.decoder.run(ort::inputs![
                    "targets" => targets,
                    "target_length" => target_length,
                    "states.1" => h_in,
                    "onnx::LSTM_3" => c_in,
                ])?;
                let dec_out = extract_f32(&dec_outputs, "outputs")?; // [1, 640, 1]
                let dec_col: Vec<f32> = dec_out
                    .into_dimensionality::<ndarray::Ix3>()?
                    .slice(s![0, .., 0])
                    .to_vec();

                let h_new = extract_f32(&dec_outputs, "states")?
                    .into_dimensionality::<ndarray::Ix3>()?
                    .into_owned();
                let c_new = extract_f32(&dec_outputs, "74")?
                    .into_dimensionality::<ndarray::Ix3>()?
                    .into_owned();

                let dec_frame = Array3::from_shape_vec((1, 640, 1), dec_col)?;
                let join_outputs = self.joiner.run(ort::inputs![
                    "encoder_outputs" => enc_frame.clone(),
                    "decoder_outputs" => dec_frame,
                ])?;
                let logits = extract_f32(&join_outputs, "outputs")?;
                let it = argmax(&logits);

                if it == blank || emits >= 10 {
                    break;
                }

                emitted.push(it);
                prev_token = it;
                match p.state_order {
                    StateOrder::HC => (h, c) = (h_new, c_new),
                    StateOrder::CH => (c, h) = (c_new, h_new),
                }
                emits += 1;
            }
        }

        Ok(emitted)
    }

    /// 30 s chunks with 0.5 s overlap; python-equivalent behaviour.
    fn decode_chunked_with(&self, samples: &[f32], p: &DecodeParams) -> anyhow::Result<Decoded> {
        let sr = crate::config::SAMPLE_RATE;
        let chunk_samples = (crate::config::CHUNK_SECONDS * sr as f32) as usize;
        let overlap_samples = (crate::config::CHUNK_OVERLAP_SECONDS * sr as f32) as usize;
        let step = chunk_samples - overlap_samples;

        let mut chunk_texts: Vec<String> = Vec::new();
        let mut all_tokens: Vec<i64> = Vec::new();

        let mut start = 0usize;
        while start < samples.len() {
            let end = (start + chunk_samples).min(samples.len());
            let chunk = &samples[start..end];

            if chunk.len() < (0.5 * sr as f32) as usize {
                break;
            }

            let decoded = self.decode_single_with(chunk, p)?;
            all_tokens.extend(decoded.token_ids.iter().copied());
            if !decoded.text.is_empty() {
                chunk_texts.push(decoded.text);
            }

            if end == samples.len() {
                break;
            }
            start += step;
        }

        Ok(Decoded {
            text: merge_texts(&chunk_texts),
            token_ids: all_tokens,
        })
    }

    pub fn tokens_to_text(&self, token_ids: &[i64]) -> String {
        let mut text = String::new();
        for &id in token_ids {
            text.push_str(self.tokens.token(id));
        }
        text.trim().to_string()
    }
}

fn load_session(path: &Path, threads: usize) -> anyhow::Result<Session> {
    Ok(Session::builder()?
        .with_optimization_level(GraphOptimizationLevel::Level1)?
        .with_intra_threads(threads)?
        .commit_from_file(path)?)
}

fn extract_f32(outputs: &SessionOutputs, name: &str) -> anyhow::Result<ArrayD<f32>> {
    let v = outputs
        .get(name)
        .ok_or_else(|| anyhow::anyhow!("missing output {name}"))?;
    let view = v.try_extract_array()?;
    Ok(view.as_standard_layout().into_owned().into_dyn())
}

fn extract_i64(outputs: &SessionOutputs, name: &str) -> anyhow::Result<ArrayD<i64>> {
    let v = outputs
        .get(name)
        .ok_or_else(|| anyhow::anyhow!("missing output {name}"))?;
    let view = v.try_extract_array()?;
    Ok(view.as_standard_layout().into_owned().into_dyn())
}

fn argmax(logits: &ArrayD<f32>) -> i64 {
    let mut best = 0i64;
    let mut best_v = f32::NEG_INFINITY;
    for (i, &v) in logits.iter().enumerate() {
        if v > best_v {
            best_v = v;
            best = i as i64;
        }
    }
    best
}

/// Merge chunk texts: drop repeated overlap words (python `_merge_texts`).
pub fn merge_texts(texts: &[String]) -> String {
    let mut merged: Vec<&str> = Vec::new();
    for text in texts {
        let words: Vec<&str> = text.split_whitespace().collect();
        if merged.is_empty() {
            merged.extend(words.iter().copied());
            continue;
        }
        let mut matched = 0usize;
        let max_n = 5usize.min(merged.len()).min(words.len());
        for n in (1..=max_n).rev() {
            if merged[merged.len() - n..] == words[..n] {
                matched = n;
                break;
            }
        }
        merged.extend(words[matched..].iter().copied());
    }
    merged.join(" ")
}

pub fn apply_knobs(opts: &mut FbankOptions, knobs: &str) {
    for k in knobs.split(',') {
        let k = k.trim();
        match k {
            "mel:RowSum2" => opts.mel_norm = crate::fbank::MelNorm::RowSum2,
            "mel:Slaney" => opts.mel_norm = crate::fbank::MelNorm::Slaney,
            "mel:None" => opts.mel_norm = crate::fbank::MelNorm::None,
            "bin:Halve" => opts.bin_scale = crate::fbank::BinScale::Halve,
            "bin:None" => opts.bin_scale = crate::fbank::BinScale::None,
            "low:0" => opts.low_freq = 0.0,
            "low:20" => opts.low_freq = 20.0,
            "log:None" => opts.log_floor = crate::fbank::LogFloor::None,
            "log:Eps30" => opts.log_floor = crate::fbank::LogFloor::Eps30,
            _ => {}
        }
    }
}
