//! nemo-note backend — Axum + ONNX Runtime (ort) port of the Python
//! FastAPI service in `app/`.

mod api;
mod asr;
mod audio;
mod config;
mod fbank;
mod tokens;

use std::sync::Arc;

/// One calibration candidate: a decode-params override pair.
fn iter_calibration(base: &asr::DecodeParams) -> Vec<asr::DecodeParams> {
    let mut out: Vec<asr::DecodeParams> = Vec::new();
    use crate::fbank::{BinScale, LogFloor, MelNorm};
    for mel in [MelNorm::RowSum2, MelNorm::Slaney, MelNorm::None] {
        for bin in [BinScale::Halve, BinScale::None] {
            for low in [0.0f32, 20.0f32] {
                for log in [LogFloor::None, LogFloor::Eps30] {
                    let mut p = base.clone();
                    p.fbank.mel_norm = mel;
                    p.fbank.bin_scale = bin;
                    p.fbank.low_freq = low;
                    p.fbank.log_floor = log;
                    out.push(p);
                }
            }
        }
    }
    out
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let args: Vec<String> = std::env::args().collect();

    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .with_target(false)
        .init();

    let cfg = config::Config::from_env();
    cfg.validate()?;

    // ---------------- calibrate mode ----------------
    // `backend --calibrate <wav> [wav...]`
    // Sweeps decode params; prints description + text + token count.
    if args.len() >= 3 && args[1] == "--calibrate" {
        let start = std::time::Instant::now();
        let service = asr::Asr::load(&cfg)?;
        let base = service.params();
        for path in &args[2..] {
            let bytes = std::fs::read(path)?;
            let (samples, sr) = audio::decode_wav_bytes(&bytes)?;
            if sr != config::SAMPLE_RATE as u32 {
                println!("!! {path}: sample rate {sr}, expected 16k");
            }
            println!("== {path} ({} samples)", samples.len());
            for p in iter_calibration(&base) {
                let desc = p.describe();
                let t = std::time::Instant::now();
                let r = service.transcribe_with(&samples, &p);
                match r {
                    Ok(d) => {
                        println!(
                            "{:>14} | {} f32 | {:>8d}ms | {:>4d} tokens | {:?}",
                            desc.split("/").collect::<Vec<_>>().join("|"),
                            "",
                            t.elapsed().as_millis(),
                            d.token_ids.len(),
                            d.text
                        );
                    }
                    Err(e) => println!("{:>16} | ERROR: {e}", desc),
                }
            }
        }
        println!("calibrate done in {:.1}s", start.elapsed().as_secs_f64());
        return Ok(());
    }

    // ---------------- server mode ----------------
    tracing::info!("Starting up: loading ASR model...");
    let service = asr::Asr::load(&cfg)?;
    let state = Arc::new(api::AppState {
        asr: Arc::new(service),
        config: Arc::new(cfg),
    });
    tracing::info!("ASR service is ready.");

    let bind = std::env::var("BIND_ADDR").unwrap_or_else(|_| "0.0.0.0:8000".into());
    let listener = tokio::net::TcpListener::bind(&bind).await?;
    tracing::info!("listening on {bind}");
    let app = api::router(state);

    axum::serve(listener, app).await?;
    Ok(())
}
