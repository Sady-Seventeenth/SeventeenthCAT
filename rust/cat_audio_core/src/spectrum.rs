use realfft::num_complex::Complex;
use realfft::{RealFftPlanner, RealToComplex};
use std::f32::consts::PI;
use std::sync::Arc;

pub const FFT_SIZE: usize = 2048;
pub const SPECTRUM_BANDS: usize = 44;

pub struct SpectrumAnalyzer {
    fft: Arc<dyn RealToComplex<f32>>,
    hann_window: Vec<f32>,
    input: Vec<f32>,
    output: Vec<Complex<f32>>,
    scratch: Vec<Complex<f32>>,
    band_ranges: Vec<(usize, usize)>,
    bass_range: (usize, usize),
}

impl SpectrumAnalyzer {
    pub fn new(sample_rate: u32) -> Self {
        let mut planner = RealFftPlanner::<f32>::new();
        let fft = planner.plan_fft_forward(FFT_SIZE);
        let input = fft.make_input_vec();
        let output = fft.make_output_vec();
        let scratch = fft.make_scratch_vec();

        // Standard periodic/symmetric Hann window matching np.hanning(N).
        let hann_window: Vec<f32> = (0..FFT_SIZE)
            .map(|i| 0.5 * (1.0 - (2.0 * PI * i as f32 / (FFT_SIZE - 1) as f32).cos()))
            .collect();

        let sr = (sample_rate as f64).max(8000.0);
        let max_freq = 16000.0_f64.min(sr * 0.5);
        let min_freq = 35.0_f64;
        let ratio = (max_freq / min_freq).powf(1.0 / SPECTRUM_BANDS as f64);
        let bin_hz = sr / FFT_SIZE as f64;
        let max_bin = output.len().saturating_sub(1);

        let mut band_ranges = Vec::with_capacity(SPECTRUM_BANDS);
        let mut left = min_freq;
        for _ in 0..SPECTRUM_BANDS {
            let right = left * ratio;
            let lo = (left / bin_hz).ceil() as usize;
            let hi = (right / bin_hz).ceil() as usize;
            band_ranges.push((lo.min(max_bin), hi.min(max_bin + 1)));
            left = right;
        }

        let bass_lo = (35.0 / bin_hz).ceil() as usize;
        let bass_hi = (220.0 / bin_hz).ceil() as usize;

        Self {
            fft,
            hann_window,
            input,
            output,
            scratch,
            band_ranges,
            bass_range: (bass_lo.min(max_bin), bass_hi.min(max_bin + 1)),
        }
    }

    pub fn compute(&mut self, mono_tail: &[f32]) -> (Vec<f32>, f32) {
        if mono_tail.len() < FFT_SIZE {
            return (vec![0.0; SPECTRUM_BANDS], 0.0);
        }
        let slice = &mono_tail[mono_tail.len() - FFT_SIZE..];
        for ((dst, &sample), &win) in self
            .input
            .iter_mut()
            .zip(slice.iter())
            .zip(self.hann_window.iter())
        {
            *dst = sample * win;
        }

        if self
            .fft
            .process_with_scratch(&mut self.input, &mut self.output, &mut self.scratch)
            .is_err()
        {
            return (vec![0.0; SPECTRUM_BANDS], 0.0);
        }

        let scale = 4.0 / FFT_SIZE as f32;
        let mut bands = Vec::with_capacity(SPECTRUM_BANDS);
        for &(lo, hi) in &self.band_ranges {
            let mut max_mag = 0.0_f32;
            if lo < hi {
                for c in &self.output[lo..hi] {
                    let mag = c.norm() * scale;
                    if mag > max_mag {
                        max_mag = mag;
                    }
                }
            }
            let db = 20.0 * max_mag.max(1e-5).log10();
            bands.push(((db + 60.0) / 60.0).clamp(0.0, 1.0));
        }

        let (blo, bhi) = self.bass_range;
        let bass = if blo < bhi {
            let mut sum_sq = 0.0_f32;
            for c in &self.output[blo..bhi] {
                let mag = c.norm() * scale;
                sum_sq += mag * mag;
            }
            let rms = (sum_sq / (bhi - blo) as f32).sqrt();
            (rms * 4.0).min(1.0)
        } else {
            0.0
        };

        (bands, bass)
    }
}
