//! Axum HTTP surface, mirroring `app/main.py` responses field-for-field:
//!   GET  /           -> {"message": ...}
//!   GET  /health     -> {"status": "ok", "model_loaded": true}
//!   POST /recognize  -> {"text", "confidence", "latency_ms", "duration_sec",
//!                        "rtf", "tokens"}
//! Errors: {"detail": "..."} with the same status codes and messages.

use std::sync::Arc;
use std::time::Instant;

use axum::{
    extract::{DefaultBodyLimit, Multipart, State},
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use crate::asr::Asr;
use crate::config::Config;

pub struct AppState {
    pub asr: Arc<Asr>,
    pub config: Arc<Config>,
}

struct ApiError {
    status: StatusCode,
    message: String,
}

impl ApiError {
    fn bad(msg: impl Into<String>) -> Self {
        Self {
            status: StatusCode::BAD_REQUEST,
            message: msg.into(),
        }
    }
    fn server(msg: impl Into<String>) -> Self {
        Self {
            status: StatusCode::INTERNAL_SERVER_ERROR,
            message: msg.into(),
        }
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.status, Json(json!({"detail": self.message}))).into_response()
    }
}

async fn root() -> Json<Value> {
    Json(json!({"message": "Shenava ASR Service is running. Visit /docs for the API."}))
}

async fn health(State(_st): State<Arc<AppState>>) -> Json<Value> {
    Json(json!({"status": "ok", "model_loaded": true}))
}

async fn recognize(
    State(st): State<Arc<AppState>>,
    mut data: Multipart,
) -> Result<Json<Value>, ApiError> {
    let t0 = Instant::now();

    // ---- Locate the uploaded 'data' file field ----
    let mut filename: Option<String> = None;
    let mut file_bytes: Option<Vec<u8>> = None;

    while let Some(field) = data
        .next_field()
        .await
        .map_err(|e| ApiError::bad(format!("multipart read failed: {e}")))?
    {
        if field.name() == Some("data") {
            filename = field.file_name().map(|s| s.to_string());
            file_bytes = Some(
                field
                    .bytes()
                    .await
                    .map_err(|e| ApiError::bad(format!("file read failed: {e}")))?
                    .into(),
            );
        }
    }

    // ---- Validation (same order & status codes as the Python service) ----
    let filename = match filename {
        Some(f) => f,
        None => return Err(ApiError::bad("No filename provided")),
    };
    let audio_bytes = match file_bytes {
        Some(b) if !b.is_empty() => b,
        _ => return Err(ApiError::bad("Empty audio file")),
    };

    if !crate::audio::is_supported(&filename) {
        return Err(ApiError::bad(format!(
            "Unsupported format. Supported: {}",
            crate::audio::SUPPORTED_FORMATS.join(", ")
        )));
    }

    // ---- Conversion (skip for .wav; the Python path does the same) ----
    let wav_bytes = if !filename.to_lowercase().ends_with(".wav") {
        match crate::audio::convert_audio_ffmpeg(
            &st.config.ffmpeg,
            &audio_bytes,
            st.config.ffmpeg_timeout,
        )
        .await
        {
            Ok(v) => v,
            Err(e) => {
                tracing::error!("Audio conversion failed: {e}");
                return Err(ApiError::bad(format!("Audio conversion failed: {e}")));
            }
        }
    } else {
        audio_bytes
    };

    // ---- Inference (blocking task; ASR sessions are Send+Sync) ----
    let asr = st.asr.clone();
    let payload = wav_bytes.clone();
    let res = tokio::task::spawn_blocking(move || -> Result<(String, f64), anyhow::Error> {
        let (waveform, sr) = crate::audio::decode_wav_bytes(&payload)?;
        if waveform.is_empty() {
            anyhow::bail!("empty waveform");
        }
        if sr as usize != crate::config::SAMPLE_RATE {
            tracing::warn!(
                "Sample rate mismatch: got {}, expected {}. Results may be degraded. Please resample to 16kHz.",
                sr,
                crate::config::SAMPLE_RATE
            );
        }
        let duration_sec = waveform.len() as f64 / sr as f64;
        let decoded = asr.transcribe(&waveform)?;
        Ok((decoded.text, duration_sec))
    })
    .await
    .map_err(|e| ApiError::server(format!("Transcription failed: {e}")))?;

    let (text, duration_sec) = match res {
        Ok(v) => v,
        Err(e) => {
            tracing::error!("Transcription failed: {e}");
            return Err(ApiError::server(format!("Transcription failed: {e}")));
        }
    };

    // ---- Metrics ----
    let total_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let rtf = if duration_sec > 0.0 {
        (total_ms / 1000.0) / duration_sec
    } else {
        0.0
    };

    tracing::info!(
        "Dur: {:.2}s | Latency: {:.1}ms | RTF: {:.4} | Conf: {:.2} | Text: {}",
        duration_sec,
        total_ms,
        rtf,
        0.0,
        text
    );

    Ok(Json(json!({
        "text": text,
        "confidence": 0.0,
        "latency_ms": round2(total_ms),
        "duration_sec": round2(duration_sec),
        "rtf": round4(rtf),
        "tokens": [],
    })))
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn round4(v: f64) -> f64 {
    (v * 10000.0).round() / 10000.0
}

pub fn router(state: Arc<AppState>) -> Router {
    Router::new()
        .route("/", get(root))
        .route("/health", get(health))
        .route("/recognize", post(recognize))
        .layer(DefaultBodyLimit::max(1024 * 1024 * 1024))
        .with_state(state)
}
