mod decoder;
mod dedup;
mod downloader;
mod dsp_eq;
mod engine;
mod spectrum;

use engine::CatAudioEngine;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;

#[pyclass]
pub struct RustAudioBackend {
    inner: CatAudioEngine,
}

#[pymethods]
impl RustAudioBackend {
    #[new]
    fn new() -> PyResult<Self> {
        let inner = CatAudioEngine::new().map_err(PyRuntimeError::new_err)?;
        Ok(Self { inner })
    }

    #[getter]
    fn sample_rate(&self) -> u32 {
        self.inner.sample_rate()
    }

    #[pyo3(signature = (path, track_id, start_ms=0))]
    fn play_file(&self, py: Python<'_>, path: &str, track_id: u64, start_ms: u64) -> PyResult<u64> {
        py.detach(|| self.inner.play_file(path, track_id, start_ms))
            .map_err(PyRuntimeError::new_err)
    }

    #[pyo3(signature = (path=None, track_id=0))]
    fn set_next_file(&self, path: Option<&str>, track_id: u64) -> PyResult<()> {
        self.inner
            .set_next_file(path, track_id)
            .map_err(PyRuntimeError::new_err)
    }

    fn pause(&self) {
        self.inner.pause();
    }

    fn resume(&self) {
        self.inner.resume();
    }

    fn stop(&self) {
        self.inner.stop();
    }

    fn seek(&self, py: Python<'_>, pos_ms: u64) -> PyResult<u64> {
        py.detach(|| self.inner.seek(pos_ms))
            .map_err(PyRuntimeError::new_err)
    }

    fn set_volume(&self, volume: f32) {
        self.inner.set_volume(volume);
    }

    fn set_equalizer(
        &self,
        enabled: bool,
        bands: Vec<f32>,
        preamp: f32,
        auto_headroom: bool,
    ) {
        let mut arr = [0.0_f32; 10];
        for (dst, &src) in arr.iter_mut().zip(bands.iter()) {
            *dst = src;
        }
        self.inner
            .set_equalizer(enabled, arr, preamp, auto_headroom);
    }

    /// Returns `(state_code, track_id, position_ms, duration_ms, error_msg)`.
    /// state_code: 0 = stopped/ended, 1 = playing, 2 = paused.
    fn poll_state(&self) -> (u8, u64, u64, u64, Option<String>) {
        self.inner.poll_state()
    }

    fn get_spectrum(&self) -> (Vec<f32>, f32) {
        self.inner.get_spectrum()
    }
}

#[pyfunction]
#[pyo3(signature = (queries, targets, check_inverted=false))]
fn match_track_pairs(
    py: Python<'_>,
    queries: Vec<(String, String, i64)>,
    targets: Vec<(String, String, String, String, i64)>,
    check_inverted: bool,
) -> Vec<Option<usize>> {
    py.detach(|| dedup::match_tracks_batch(&queries, &targets, check_inverted))
}

#[pyfunction]
#[pyo3(signature = (url, tmp_path, proxy=None))]
fn download_audio_to_cache(
    py: Python<'_>,
    url: &str,
    tmp_path: &str,
    proxy: Option<&str>,
) -> PyResult<u64> {
    py.detach(|| downloader::download_audio_to_cache(url, tmp_path, proxy))
        .map_err(PyRuntimeError::new_err)
}

#[pyfunction]
fn engine_info() -> &'static str {
    "cat_audio_core 0.1.0 (symphonia + cpal + realfft + rubato + dedup + ureq)"
}

#[pymodule]
fn cat_audio_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(engine_info, m)?)?;
    m.add_function(wrap_pyfunction!(match_track_pairs, m)?)?;
    m.add_function(wrap_pyfunction!(download_audio_to_cache, m)?)?;
    m.add_class::<RustAudioBackend>()?;
    Ok(())
}
