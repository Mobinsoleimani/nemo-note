//! Audio ingestion: WAV reading via `hound`, and ffmpeg pipe conversion for
//! every non-wav container, mirroring `app/main.py::convert_audio`.

use std::path::Path;
use std::time::Duration;

/// Extensions accepted by `/recognize` (copied verbatim from the Python app).
pub const SUPPORTED_FORMATS: &[&str] = &[
    ".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus", ".webm", ".aiff",
];

pub fn is_supported(filename: &str) -> bool {
    let lower = filename.to_lowercase();
    SUPPORTED_FORMATS.iter().any(|e| lower.ends_with(e))
}

const SAMPLES_PER_SECOND_CAP: usize = 240_000; // pre-allocation heuristic cap

/// Decode a mono or multi-channel WAV produced either by the client (`.wav`
/// uploads) or by ffmpeg (pcm_s16le, 16 kHz). Returns f32 mono samples in
/// [-1, 1] and the declared sample rate.
pub fn decode_wav_bytes(data: &[u8]) -> anyhow::Result<(Vec<f32>, u32)> {
    let mut reader = hound::WavReader::new(std::io::Cursor::new(data))?;
    let spec = reader.spec();

    let channels = spec.channels as usize;
    let sample_rate = spec.sample_rate;

    let mut interleaved: Vec<f32> = Vec::with_capacity(
        (reader.duration() as usize * channels).min(64 * SAMPLES_PER_SECOND_CAP),
    );

    fn to_f32(v: i32, bytes: u16) -> f32 {
        match bytes {
            1 => (v as i8) as f32 / 128.0,
            2 => (v as i16) as f32 / 32768.0,
            3 => {
                // 24-bit: sign-extend to 32 bits.
                let x = if v & 0x80_0000 != 0 { v | 0xff00_0000 } else { v };
                x as f32 / 8388608.0
            }
            4 => v as f32 / 2147483648.0,
            _ => 0.0,
        }
    }

    match spec.sample_format {
        hound::SampleFormat::Float => {
            for s in reader.samples::<f32>() {
                interleaved.push(s?);
            }
        }
        hound::SampleFormat::Int => {
            let bytes = spec.bits_per_sample.div_ceil(8);
            for s in reader.samples::<i32>() {
                interleaved.push(to_f32(s?, bytes));
            }
        }
    }

    // Keep only the first channel (mirrors `waveform = waveform[:, 0]`).
    let mono = if channels > 1 {
        interleaved.into_iter().step_by(channels).collect::<Vec<_>>()
    } else {
        interleaved
    };

    Ok((mono, sample_rate))
}

/// Convert an arbitrary container to 16 kHz mono s16le WAV bytes using ffmpeg,
/// exactly like `convert_audio` in the Python app (all data through pipes).
pub async fn convert_audio_ffmpeg(
    ffmpeg: &Path,
    audio_bytes: &[u8],
    timeout: Duration,
) -> anyhow::Result<Vec<u8>> {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};

    let mut cmd = tokio::process::Command::new(ffmpeg);
    cmd.args([
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        "pipe:0",
        "-ac",
        "1",
        "-ar",
        "16000", // 16 kHz — must match what the ASR expects
        "-f",
        "wav",
        "-acodec",
        "pcm_s16le",
        "pipe:1",
    ]);
    cmd.stdin(std::process::Stdio::piped());
    cmd.stdout(std::process::Stdio::piped());
    cmd.stderr(std::process::Stdio::piped());

    let mut child = cmd
        .spawn()
        .map_err(|e| anyhow::anyhow!("failed to spawn ffmpeg: {e}"))?;
    let mut stdin = child.stdin.take().ok_or_else(|| anyhow::anyhow!("ffmpeg stdin"))?;
    let mut stdout = child
        .stdout
        .take()
        .ok_or_else(|| anyhow::anyhow!("ffmpeg stdout"))?;
    let mut stderr = child
        .stderr
        .take()
        .ok_or_else(|| anyhow::anyhow!("ffmpeg stderr"))?;

    let input = audio_bytes.to_vec();
    let write_task = tokio::spawn(async move {
        let mut input: &[u8] = &input;
        loop {
            match stdin.write(input).await {
                Ok(0) | Err(_) => break,
                Ok(n) => {
                    input = &input[n..];
                    if input.is_empty() {
                        break;
                    }
                }
            }
        }
        let _ = stdin.flush().await;
        let _ = stdin.shutdown().await;
    });

    let read_task = tokio::spawn(async move {
        let mut sout = Vec::new();
        let mut serr = Vec::new();
        let (_, e) = tokio::join!(stdout.read_to_end(&mut sout), stderr.read_to_end(&mut serr));
        (sout, serr, e)
    });

    let mut tasks = tokio::join!(write_task, read_task);
    let (sout, serr, _read_err) = tasks.1;

    let status = tokio::time::timeout(timeout, child.wait()).await;
    match status {
        Ok(Ok(code)) if code.success() => {
            if sout.is_empty() {
                anyhow::bail!("ffmpeg produced no output");
            }
            Ok(sout)
        }
        Ok(Ok(_)) => {
            let msg = String::from_utf8_lossy(&serr).trim().to_string();
            if msg.is_empty() {
                anyhow::bail!("ffmpeg failed")
            } else {
                anyhow::bail!("{msg}")
            }
        }
        Ok(Err(e)) => Err(e.into()),
        Err(_) => {
            let _ = child.kill().await;
            anyhow::bail!("ffmpeg conversion timed out")
        }
    }
}
