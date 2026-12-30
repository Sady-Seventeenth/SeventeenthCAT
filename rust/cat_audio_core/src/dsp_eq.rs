use std::f64::consts::PI;

pub const EQ_FREQUENCIES: [f64; 10] = [
    31.25, 62.5, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0,
];
const EQ_Q: f64 = 1.35;

#[derive(Clone, Debug, PartialEq)]
pub struct EqSettings {
    pub enabled: bool,
    pub bands: [f32; 10],
    pub preamp: f32,
    pub auto_headroom: bool,
}

impl Default for EqSettings {
    fn default() -> Self {
        Self {
            enabled: false,
            bands: [0.0; 10],
            preamp: 0.0,
            auto_headroom: true,
        }
    }
}

#[derive(Clone, Copy, Debug)]
struct BiquadCoeffs {
    b0: f64,
    b1: f64,
    b2: f64,
    a1: f64,
    a2: f64,
}

impl BiquadCoeffs {
    fn identity() -> Self {
        Self {
            b0: 1.0,
            b1: 0.0,
            b2: 0.0,
            a1: 0.0,
            a2: 0.0,
        }
    }

    fn peaking_eq(freq: f64, gain_db: f64, sample_rate: f64) -> Self {
        if gain_db.abs() < 0.01 || freq >= sample_rate * 0.48 || sample_rate <= 0.0 {
            return Self::identity();
        }
        let w0 = 2.0 * PI * freq / sample_rate;
        let a = 10.0_f64.powf(gain_db / 40.0);
        let alpha = w0.sin() / (2.0 * EQ_Q);
        let cos_w0 = w0.cos();

        let b0 = 1.0 + alpha * a;
        let b1 = -2.0 * cos_w0;
        let b2 = 1.0 - alpha * a;
        let a0 = 1.0 + alpha / a;
        let a1 = -2.0 * cos_w0;
        let a2 = 1.0 - alpha / a;

        Self {
            b0: b0 / a0,
            b1: b1 / a0,
            b2: b2 / a0,
            a1: a1 / a0,
            a2: a2 / a0,
        }
    }

    fn magnitude_at(&self, w0: f64) -> f64 {
        let cos1 = (-w0).cos();
        let sin1 = (-w0).sin();
        let cos2 = (-2.0 * w0).cos();
        let sin2 = (-2.0 * w0).sin();

        let num_re = self.b0 + self.b1 * cos1 + self.b2 * cos2;
        let num_im = self.b1 * sin1 + self.b2 * sin2;
        let den_re = 1.0 + self.a1 * cos1 + self.a2 * cos2;
        let den_im = self.a1 * sin1 + self.a2 * sin2;

        let num = (num_re * num_re + num_im * num_im).sqrt();
        let den = (den_re * den_re + den_im * den_im).sqrt().max(1e-12);
        num / den
    }
}

#[derive(Clone, Copy, Debug, Default)]
struct BiquadState {
    z1: f64,
    z2: f64,
}

impl BiquadState {
    #[inline]
    fn process(&mut self, x: f64, c: &BiquadCoeffs) -> f64 {
        let y = c.b0 * x + self.z1;
        self.z1 = c.b1 * x - c.a1 * y + self.z2;
        self.z2 = c.b2 * x - c.a2 * y;
        y
    }
}

#[derive(Clone)]
struct FilterBank {
    coeffs: [BiquadCoeffs; 10],
    states: [[BiquadState; 10]; 2],
    gain_linear: f64,
}

impl FilterBank {
    fn from_settings(settings: &EqSettings, sample_rate: f64) -> Self {
        let mut coeffs = [BiquadCoeffs::identity(); 10];
        if settings.enabled {
            for (i, (&freq, &gain_db)) in EQ_FREQUENCIES.iter().zip(settings.bands.iter()).enumerate()
            {
                let safe = if gain_db.is_finite() { gain_db } else { 0.0 };
                let clamped = (safe as f64).clamp(-12.0, 12.0);
                coeffs[i] = BiquadCoeffs::peaking_eq(freq, clamped, sample_rate);
            }
        }

        let safe_preamp = if settings.preamp.is_finite() { settings.preamp } else { 0.0 };
        let mut gain_linear = if settings.enabled {
            10.0_f64.powf((safe_preamp as f64).clamp(-12.0, 12.0) / 20.0)
        } else {
            1.0
        };

        if settings.enabled && settings.auto_headroom {
            let mut max_resp = 1.0_f64;
            // Sample the log-frequency grid to match Python's auto_headroom peak normalization.
            let steps = 512;
            let f_min = 20.0_f64;
            let f_max = (sample_rate * 0.49).max(f_min + 1.0);
            let ratio = (f_max / f_min).powf(1.0 / steps as f64);
            let mut f = f_min;
            for _ in 0..=steps {
                let w = 2.0 * PI * f / sample_rate;
                let mut mag = gain_linear;
                for c in &coeffs {
                    mag *= c.magnitude_at(w);
                }
                if mag > max_resp {
                    max_resp = mag;
                }
                f *= ratio;
            }
            if max_resp > 1.0 {
                gain_linear /= max_resp;
            }
        }

        Self {
            coeffs,
            states: [[BiquadState::default(); 10]; 2],
            gain_linear,
        }
    }

    #[inline]
    fn process_frame(&mut self, left: f64, right: f64) -> (f64, f64) {
        let mut l = left * self.gain_linear;
        let mut r = right * self.gain_linear;
        for i in 0..10 {
            l = self.states[0][i].process(l, &self.coeffs[i]);
            r = self.states[1][i].process(r, &self.coeffs[i]);
        }
        (l, r)
    }

    fn reset(&mut self) {
        self.states = [[BiquadState::default(); 10]; 2];
    }
}

pub struct EqualizerProcessor {
    sample_rate: f64,
    settings: EqSettings,
    active: FilterBank,
    fading_from: Option<FilterBank>,
    fade_pos: usize,
    fade_len: usize,
}

impl EqualizerProcessor {
    pub fn new(sample_rate: u32) -> Self {
        let sr = (sample_rate as f64).max(8000.0);
        let settings = EqSettings::default();
        let active = FilterBank::from_settings(&settings, sr);
        Self {
            sample_rate: sr,
            settings,
            active,
            fading_from: None,
            fade_pos: 0,
            fade_len: (sr * 0.035).round().max(1.0) as usize,
        }
    }

    pub fn update_settings(&mut self, new_settings: EqSettings) {
        if new_settings == self.settings {
            return;
        }
        let mut next = FilterBank::from_settings(&new_settings, self.sample_rate);
        // Copy delay-line state for smooth transitions when staying enabled,
        // and crossfade over 35 ms so curve edits never click.
        if self.settings.enabled && new_settings.enabled {
            next.states = self.active.states;
        }
        let prev = std::mem::replace(&mut self.active, next);
        self.fading_from = Some(prev);
        self.fade_pos = 0;
        self.settings = new_settings;
    }

    pub fn reset(&mut self) {
        self.active.reset();
        self.fading_from = None;
        self.fade_pos = 0;
    }

    #[inline]
    pub fn process_stereo(&mut self, left: f32, right: f32) -> (f32, f32) {
        if !self.settings.enabled && self.fading_from.is_none() {
            return (left, right);
        }
        let l_in = left as f64;
        let r_in = right as f64;
        let (l_new, r_new) = if self.settings.enabled {
            self.active.process_frame(l_in, r_in)
        } else {
            (l_in, r_in)
        };

        let (l_out, r_out) = if let Some(prev) = self.fading_from.as_mut() {
            let (l_old, r_old) = prev.process_frame(l_in, r_in);
            let t = (self.fade_pos as f64 / self.fade_len as f64).clamp(0.0, 1.0);
            self.fade_pos += 1;
            if self.fade_pos >= self.fade_len {
                self.fading_from = None;
            }
            (l_old * (1.0 - t) + l_new * t, r_old * (1.0 - t) + r_new * t)
        } else {
            (l_new, r_new)
        };

        (
            if l_out.is_finite() { l_out.clamp(-1.0, 1.0) as f32 } else { 0.0 },
            if r_out.is_finite() { r_out.clamp(-1.0, 1.0) as f32 } else { 0.0 },
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn eq_extreme_and_non_finite_inputs_stay_bounded() {
        for &sr in &[8000_u32, 44100, 48000, 192000] {
            for &auto_headroom in &[true, false] {
                let mut eq = EqualizerProcessor::new(sr);
                eq.update_settings(EqSettings {
                    enabled: true,
                    bands: [12.0, 12.0, 12.0, -12.0, 12.0, f32::NAN, f32::INFINITY, -12.0, 12.0, 12.0],
                    preamp: 12.0,
                    auto_headroom,
                });
                for i in 0..2048 {
                    let s = ((i as f32) * 0.1).sin();
                    let (l, r) = eq.process_stereo(s, -s);
                    assert!(l.is_finite() && (-1.0..=1.0).contains(&l));
                    assert!(r.is_finite() && (-1.0..=1.0).contains(&r));
                }
                // Non-finite settings must not poison filter state.
                eq.update_settings(EqSettings {
                    enabled: true,
                    bands: [0.0; 10],
                    preamp: f32::NAN,
                    auto_headroom: true,
                });
                let (l, r) = eq.process_stereo(0.25, -0.25);
                assert!(l.is_finite() && r.is_finite());
            }
        }
    }
}
