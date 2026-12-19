//! 80-bin Kaldi-style fbank front-end, replicating the sherpa-onnx /
//! kaldifeat pipeline used for NeMo transducer models:
//!
//! frame 25ms/10ms (400/160 samples @16 kHz) -> DC removal -> preemphasis
//! (0.97) -> Povey window -> rfft (nfft = frame length, no pow2 rounding)
//! -> |X|^2 power spectrum -> mel filterbank (HTK mel) -> ln -> optional
//! per-utterance normalization.
//!
//! Details that differ between frameworks (mel-bank scaling, halving of the
//! dc/nyquist bins, log floor) are options so the exact convention can be
//! calibrated against the reference implementation.

use ndarray::Array2;
use realfft::RealFftPlanner;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MelNorm {
    /// Plain triangular filters, peak weight 1.
    None,
    /// Kaldi convention: scale every row so its weights sum to 2.
    RowSum2,
    /// Slaney/librosa convention: weight divided by mel-band width.
    Slaney,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BinScale {
    /// Kaldi: halve the dc bin (0) and the nyquist bin (nfft/2) of the power
    /// spectrum before filterbank accumulation.
    Halve,
    /// No edge-bin scaling.
    None,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LogFloor {
    None,
    Eps10,
    Eps30,
}

#[derive(Debug, Clone)]
pub struct FbankOptions {
    pub frame_length: usize,     // samples
    pub frame_shift: usize,      // samples
    pub preemph: f32,
    pub remove_dc_offset: bool,
    pub mel_bins: usize,
    pub low_freq: f32, // Hz
    pub mel_norm: MelNorm,
    pub bin_scale: BinScale,
    pub log_floor: LogFloor,
    pub normalize: Option<crate::config::FbankNormalize>,
}

impl FbankOptions {
    /// Starting point used for the parity sweep.
    pub fn calibrate_default(normalize: Option<crate::config::FbankNormalize>) -> Self {
        Self {
            frame_length: 400,
            frame_shift: 160,
            preemph: 0.97,
            remove_dc_offset: true,
            mel_bins: 80,
            low_freq: 0.0,
            mel_norm: MelNorm::RowSum2,
            bin_scale: BinScale::Halve,
            log_floor: LogFloor::None,
            normalize,
        }
    }

    pub fn variants() -> &'static [( &'static str, fn(&mut FbankOptions) )] {
        &[
            (
                "mel:RowSum2",
                |o: &mut FbankOptions| o.mel_norm = MelNorm::RowSum2,
            ),
            (
                "mel:Slaney",
                |o: &mut FbankOptions| o.mel_norm = MelNorm::Slaney,
            ),
            (
                "mel:None",
                |o: &mut FbankOptions| o.mel_norm = MelNorm::None,
            ),
            (
                "bin:Halve",
                |o: &mut FbankOptions| o.bin_scale = BinScale::Halve,
            ),
            (
                "bin:None",
                |o: &mut FbankOptions| o.bin_scale = BinScale::None,
            ),
            (
                "low:0",
                |o: &mut FbankOptions| o.low_freq = 0.0,
            ),
            (
                "low:20",
                |o: &mut FbankOptions| o.low_freq = 20.0,
            ),
            (
                "log:None",
                |o: &mut FbankOptions| o.log_floor = LogFloor::None,
            ),
            (
                "log:Eps30",
                |o: &mut FbankOptions| o.log_floor = LogFloor::Eps30,
            ),
        ]
    }
}

/// Mel warp (HTK, like kaldi): mel = 1127 * ln(1 + hz / 700).
fn hz_to_mel(hz: f32) -> f32 {
    1127.0 * (1.0 + hz / 700.0).ln()
}

fn mel_to_hz(mel: f32) -> f32 {
    700.0 * ((mel / 1127.0).exp() - 1.0)
}

#[derive(Debug)]
pub struct Fbank {
    opts: FbankOptions,
    window: Vec<f32>,
    mel_bank: Vec<Vec<f32>>, // [mel_bins][nfft/2 + 1]
    nfft: usize,
    planner: RealFftPlanner<f32>,
    low_freq: f32,
}

impl Fbank {
    pub fn new(opts: FbankOptions, sample_rate: usize) -> Self {
        let frame_len = opts.frame_length;
        let nfft = frame_len; // round_to_power_of_two = false

        // Povey window: (0.5 - 0.5 cos(2*pi*n/(N-1)))^0.85
        let window: Vec<f32> = (0..frame_len)
            .map(|n| {
                let a = 0.5 - 0.5 * (2.0 * std::f32::consts::PI * n as f32 / frame_len as f32);
                // n == 0 gives 0^0.85 = 0; avoid NaN negative base
                let a = a.max(0.0);
                a.powf(0.85)
            })
            .collect();

        // Mel filterbank, kaldi layout.
        let low_hz = opts.low_freq;
        let high_hz = sample_rate as f32 / 2.0; // high_freq = 0 -> nyquist (kaldi)
        let low_mel = hz_to_mel(low_hz);
        let high_mel = hz_to_mel(high_hz);
        let mel_delta = (high_mel - low_mel) / (opts.mel_bins as f32 + 1.0);

        let nfft_bins = nfft / 2 + 1;
        let fft_freq: Vec<f32> = (0..nfft_bins)
            .map(|b| b as f32 * sample_rate as f32 / nfft as f32)
            .collect();

        let mut mel_bank: Vec<Vec<f32>> = Vec::with_capacity(opts.mel_bins);
        for b in 0..opts.mel_bins {
            let left = mel_to_hz(low_mel + b as f32 * mel_delta);
            let center = mel_to_hz(low_mel + (b + 1) as f32 * mel_delta);
            let right = mel_to_hz(low_mel + (b + 2) as f32 * mel_delta);

            let mut row = vec![0.0f32; nfft_bins];
            for (j, &f) in fft_freq.iter().enumerate() {
                if f >= left && f < center {
                    row[j] = (f - left) / (center - left).max(1e-10);
                } else if f >= center && f <= right {
                    row[j] = (right - f) / (right - center).max(1e-10);
                }
            }
            match opts.mel_norm {
                MelNorm::None => {
                    // Plain triangle, peak weight 1.
                }
                MelNorm::RowSum2 => {
                    // Normalize rows so each sums to 2 (kaldi).
                    let row_sum: f32 = row.iter().sum();
                    if row_sum > 0.0 {
                        let s = 2.0 / row_sum;
                        for w in row.iter_mut() {
                            *w *= s;
                        }
                    }
                }
                MelNorm::Slaney => {
                    // librosa-style slaney: weights scaled by 2 / (band width in Hz).
                    let inv = 2.0 / ((right - left).max(1e-10));
                    for w in row.iter_mut() {
                        *w *= inv;
                    }
                }
            }
            mel_bank.push(row);
        }

        let mut planner = RealFftPlanner::<f32>::new();
        let fft = planner.plan_fft_forward(nfft);

        Self {
            opts,
            window,
            mel_bank,
            nfft,
            planner,
            fft,
            low_freq,
        }
    }

    pub fn options(&self) -> &FbankOptions {
        &self.opts
    }

    /// Full-utterance fbank. Input must be mono 16 kHz. Returns [T, mel_bins];
    /// empty when the clip is shorter than one frame (kaldi snip_edges).
    pub fn compute(&mut self, samples: &[f32]) -> Array2<f32> {
        let frame_len = self.opts.frame_length;
        let shift = self.opts.frame_shift;
        let n = samples.len();

        let num_frames = if n < frame_len {
            0 // snip_edges=true: cannot form a full frame
        } else {
            (n - frame_len) / shift + 1
        };
        if num_frames == 0 {
            return Array2::zeros((0, self.opts.mel_bins));
        }

        let fft = self.planner.plan_fft_forward(self.nfft);
        let nfft_bins = self.nfft / 2 + 1;
        let mut power = Vec::<Vec<f32>>::with_capacity(num_frames);

        for t in 0..num_frames {
            let start = t * shift;
            let seg = &samples[start..start + frame_len];

            // remove_dc_offset (means of the frame)
            let mut frame: Vec<f32> = seg.to_vec();
            if self.opts.remove_dc_offset {
                let mean: f32 = frame.iter().sum::<f32>() / frame_len as f32;
                for v in frame.iter_mut() {
                    *v -= mean;
                }
            }

            // preemphasis: frame[k] - a * frame[k-1], first sample scaled.
            let a = self.opts.preemph;
            for k in (1..frame.len()).rev() {
                frame[k] -= a * frame[k - 1];
            }
            frame[0] *= 1.0 - a;

            // Povey window
            for k in 0..frame_len {
                frame[k] *= self.window[k];
            }

            // rfft (frame length, pow-of-two rounding off)
            let mut buf = vec![0.0f32; frame_len];
            buf.copy_from_slice(&frame);
            let mut spec = fft.process(&mut buf).expect("fft of len>0");

            // power spectrum |X|^2
            // (realfft FFT_CLOCKS: scaled? realfft handles scaling itself.)
            let mut ps: Vec<f32> = spec.iter().map(|c| c.re * c.re + c.im * c.im).collect();

            // kaldi halving on edge bins
            if self.opts.bin_scale == BinScale::Halve {
                ps[0] *= 0.5;
                if nfft_bins > 1 {
                    ps[nfft_bins - 1] *= 0.5;
                }
            }

            power.push(ps);
        }

        // Mel accumulation
        let mut feats = Array2::<f32>::zeros((num_frames, self.opts.mel_bins));
        for t in 0..num_frames {
            let ps = &power[t];
            for b in 0..self.opts.mel_bins {
                let row = &self.mel_bank[b];
                let mut acc = 0.0f32;
                for (j, &w) in row.iter().enumerate() {
                    if w != 0.0 {
                        acc += w * ps[j];
                    }
                }
                // Natural log with chosen floor.
                let floored = match self.opts.log_floor {
                    LogFloor::None => {
                        if acc <= 0.0 {
                            acc.max(f32::MIN_POSITIVE) // avoid -inf
                        } else {
                            acc
                        }
                    }
                    LogFloor::Eps10 => acc.max(1e-10),
                    LogFloor::Eps30 => acc.max(1e-30),
                };
                feats[[t, b]] = floored.ln();
            }
        }

        // Per-utterance normalization over time dimension per feature dim.
        match self.opts.normalize {
            None | Some(crate::config::FbankNormalize::None) => {}
            Some(crate::config::FbankNormalize::MeanOnly) => {
                normalize_mean(&mut feats);
            }
            Some(crate::config::FbankNormalize::PerFeature) => {
                normalize_mean_std(&mut feats);
            }
        }

        feats
    }
}

fn normalize_mean(feats: &mut Array2<f32>) {
    let (n_t, n_f) = feats.dim();
    if n_t == 0 {
        return;
    }
    for f in 0..n_f {
        let mut mean = 0.0f64;
        for t in 0..n_t {
            mean += feats[[t, f]] as f64;
        }
        mean /= n_t as f64;
        for t in 0..n_t {
            feats[[t, f]] -= mean as f32;
        }
    }
}

fn normalize_mean_std(feats: &mut Array2<f32>) {
    let (n_t, n_f) = feats.dim();
    if n_t == 0 {
        return;
    }
    for f in 0..n_f {
        let mut mean = 0.0f64;
        for t in 0..n_t {
            mean += feats[[t, f]] as f64;
        }
        mean /= n_t as f64;
        let mut var = 0.0f64;
        for t in 0..n_t {
            let d = feats[[t, f]] as f64 - mean;
            var += d * d;
        }
        var /= n_t as f64;
        let std = var.sqrt().max(1e-10);
        for t in 0..n_t {
            feats[[t, f]] = ((feats[[t, f]] as f64 - mean) / std) as f32;
        }
    }
}
