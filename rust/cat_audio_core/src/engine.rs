use crate::decoder::DecodedAudioSource;
use crate::dsp_eq::{EqSettings, EqualizerProcessor};
use crate::spectrum::{SpectrumAnalyzer, FFT_SIZE};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{Sample, SampleFormat, Stream, StreamConfig};
use ringbuf::traits::{Consumer, Observer, Producer, Split};
use ringbuf::{HeapCons, HeapProd, HeapRb};
use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, AtomicU64, AtomicU8, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

const STATE_STOPPED: u8 = 0;
const STATE_PLAYING: u8 = 1;
const STATE_PAUSED: u8 = 2;

const FLAG_AUDIO: u8 = 0;
const FLAG_TRACK_START: u8 = 1;
const FLAG_EOF: u8 = 2;

const RB_SECONDS: usize = 3;
const SPEC_RB_SAMPLES: usize = 32768;
const RT_CHUNK_FRAMES: usize = 512;

#[derive(Clone, Copy, Default)]
struct StreamFrame {
    l: f32,
    r: f32,
    frame_gen: u32,
    track_id: u64,
    duration_ms: u64,
    start_pos_ms: u64,
    flags: u8,
}

enum DecoderCommand {
    Play {
        path: PathBuf,
        track_id: u64,
        start_ms: u64,
        reply: mpsc::Sender<Result<u64, String>>,
    },
    SetNext {
        next: Option<(PathBuf, u64)>,
    },
    Seek {
        pos_ms: u64,
        reply: mpsc::Sender<Result<u64, String>>,
    },
    Stop,
    Shutdown,
}

struct SharedState {
    playback_state: AtomicU8,
    active_gen: AtomicU32,

    // SeqLock-protected telemetry snapshot (odd seq = write in progress).
    snap_seq: AtomicU64,
    snap_track_id: AtomicU64,
    snap_duration_ms: AtomicU64,
    snap_base_pos_ms: AtomicU64,
    snap_track_frames: AtomicU64,

    volume_bits: AtomicU32,
    eq_version: AtomicU64,
    eq_settings: Mutex<EqSettings>,
    last_error: Mutex<Option<String>>,
}

impl SharedState {
    fn new() -> Self {
        Self {
            playback_state: AtomicU8::new(STATE_STOPPED),
            active_gen: AtomicU32::new(1),
            snap_seq: AtomicU64::new(0),
            snap_track_id: AtomicU64::new(0),
            snap_duration_ms: AtomicU64::new(0),
            snap_base_pos_ms: AtomicU64::new(0),
            snap_track_frames: AtomicU64::new(0),
            volume_bits: AtomicU32::new(1.0_f32.to_bits()),
            eq_version: AtomicU64::new(0),
            eq_settings: Mutex::new(EqSettings::default()),
            last_error: Mutex::new(None),
        }
    }

    #[inline]
    fn write_snapshot(&self, track_id: u64, duration_ms: u64, base_pos_ms: u64, track_frames: u64) {
        let s = self.snap_seq.load(Ordering::Relaxed);
        self.snap_seq.store(s.wrapping_add(1), Ordering::Release);
        self.snap_track_id.store(track_id, Ordering::Release);
        self.snap_duration_ms.store(duration_ms, Ordering::Release);
        self.snap_base_pos_ms.store(base_pos_ms, Ordering::Release);
        self.snap_track_frames.store(track_frames, Ordering::Release);
        self.snap_seq.store(s.wrapping_add(2), Ordering::Release);
    }

    fn read_snapshot(&self, sample_rate: u32) -> (u8, u64, u64, u64) {
        loop {
            let s1 = self.snap_seq.load(Ordering::Acquire);
            if s1 & 1 != 0 {
                std::hint::spin_loop();
                continue;
            }
            let state = self.playback_state.load(Ordering::Acquire);
            let track_id = self.snap_track_id.load(Ordering::Acquire);
            let duration_ms = self.snap_duration_ms.load(Ordering::Acquire);
            let base_pos_ms = self.snap_base_pos_ms.load(Ordering::Acquire);
            let track_frames = self.snap_track_frames.load(Ordering::Acquire);
            let s2 = self.snap_seq.load(Ordering::Acquire);
            if s1 == s2 {
                let pos_ms = base_pos_ms.saturating_add(track_frames * 1000 / sample_rate as u64);
                let pos_ms = if duration_ms > 0 {
                    pos_ms.min(duration_ms)
                } else {
                    pos_ms
                };
                return (state, track_id, pos_ms, duration_ms);
            }
        }
    }

    fn set_error(&self, msg: impl Into<String>) {
        if let Ok(mut guard) = self.last_error.lock() {
            *guard = Some(msg.into());
        }
    }

    fn clear_error(&self) {
        if let Ok(mut guard) = self.last_error.lock() {
            *guard = None;
        }
    }

    fn take_error(&self) -> Option<String> {
        self.last_error.lock().ok().and_then(|mut g| g.take())
    }
}

pub struct CatAudioEngine {
    sample_rate: u32,
    shared: Arc<SharedState>,
    cmd_tx: mpsc::Sender<DecoderCommand>,
    decoder_thread: Option<JoinHandle<()>>,
    _stream: Stream,
    spec_cons: Mutex<HeapCons<f32>>,
    spec_tail: Mutex<VecDeque<f32>>,
    analyzer: Mutex<SpectrumAnalyzer>,
}

impl CatAudioEngine {
    pub fn new() -> Result<Self, String> {
        let host = cpal::default_host();
        let device = host
            .default_output_device()
            .ok_or_else(|| "Не найдено устройство вывода звука".to_string())?;
        let supported = device
            .default_output_config()
            .map_err(|e| format!("Не удалось получить конфигурацию аудио: {e}"))?;

        let sample_format = supported.sample_format();
        let sample_rate = supported.sample_rate();
        let out_channels = (supported.channels() as usize).max(1);
        let config: StreamConfig = supported.into();

        let shared = Arc::new(SharedState::new());
        let rb_frames = (sample_rate as usize) * RB_SECONDS;
        let (pcm_prod, pcm_cons) = HeapRb::<StreamFrame>::new(rb_frames).split();
        let (spec_prod, spec_cons) = HeapRb::<f32>::new(SPEC_RB_SAMPLES).split();

        let stream = build_output_stream(
            &device,
            &config,
            sample_format,
            out_channels,
            sample_rate,
            Arc::clone(&shared),
            pcm_cons,
            spec_prod,
        )?;
        stream
            .play()
            .map_err(|e| format!("Не удалось запустить аудиопоток: {e}"))?;

        let (cmd_tx, cmd_rx) = mpsc::channel();
        let dec_shared = Arc::clone(&shared);
        let decoder_thread = thread::Builder::new()
            .name("cat-rust-decoder".to_string())
            .spawn(move || decoder_loop(sample_rate, dec_shared, pcm_prod, cmd_rx))
            .map_err(|e| format!("Не удалось запустить поток декодера: {e}"))?;

        Ok(Self {
            sample_rate,
            shared,
            cmd_tx,
            decoder_thread: Some(decoder_thread),
            _stream: stream,
            spec_cons: Mutex::new(spec_cons),
            spec_tail: Mutex::new(VecDeque::with_capacity(FFT_SIZE * 2)),
            analyzer: Mutex::new(SpectrumAnalyzer::new(sample_rate)),
        })
    }

    pub fn sample_rate(&self) -> u32 {
        self.sample_rate
    }

    pub fn play_file(&self, path: &str, track_id: u64, start_ms: u64) -> Result<u64, String> {
        self.shared.clear_error();
        self.clear_spectrum();
        let (tx, rx) = mpsc::channel();
        self.cmd_tx
            .send(DecoderCommand::Play {
                path: PathBuf::from(path),
                track_id,
                start_ms,
                reply: tx,
            })
            .map_err(|_| "Поток декодера остановлен".to_string())?;
        rx.recv()
            .map_err(|_| "Декодер не ответил".to_string())?
    }

    pub fn set_next_file(&self, path: Option<&str>, track_id: u64) -> Result<(), String> {
        let next = path.map(|p| (PathBuf::from(p), track_id));
        self.cmd_tx
            .send(DecoderCommand::SetNext { next })
            .map_err(|_| "Поток декодера остановлен".to_string())
    }

    pub fn pause(&self) {
        let _ = self.shared.playback_state.compare_exchange(
            STATE_PLAYING,
            STATE_PAUSED,
            Ordering::AcqRel,
            Ordering::Acquire,
        );
    }

    pub fn resume(&self) {
        let _ = self.shared.playback_state.compare_exchange(
            STATE_PAUSED,
            STATE_PLAYING,
            Ordering::AcqRel,
            Ordering::Acquire,
        );
    }

    pub fn stop(&self) {
        self.shared
            .playback_state
            .store(STATE_STOPPED, Ordering::Release);
        self.shared.active_gen.fetch_add(1, Ordering::AcqRel);
        self.clear_spectrum();
        let _ = self.cmd_tx.send(DecoderCommand::Stop);
    }

    pub fn seek(&self, pos_ms: u64) -> Result<u64, String> {
        self.clear_spectrum();
        let (tx, rx) = mpsc::channel();
        self.cmd_tx
            .send(DecoderCommand::Seek { pos_ms, reply: tx })
            .map_err(|_| "Поток декодера остановлен".to_string())?;
        rx.recv()
            .map_err(|_| "Декодер не ответил".to_string())?
    }

    pub fn clear_spectrum(&self) {
        let mut drained = [0.0_f32; 4096];
        if let Ok(mut cons) = self.spec_cons.lock() {
            while cons.pop_slice(&mut drained) > 0 {}
        }
        if let Ok(mut tail) = self.spec_tail.lock() {
            tail.clear();
        }
    }

    pub fn set_volume(&self, volume: f32) {
        if !volume.is_finite() {
            return;
        }
        let clamped = volume.clamp(0.0, 1.0);
        self.shared
            .volume_bits
            .store(clamped.to_bits(), Ordering::Release);
    }

    pub fn set_equalizer(
        &self,
        enabled: bool,
        bands: [f32; 10],
        preamp: f32,
        auto_headroom: bool,
    ) {
        let mut safe_bands = [0.0_f32; 10];
        for (dst, &src) in safe_bands.iter_mut().zip(bands.iter()) {
            *dst = if src.is_finite() { src.clamp(-12.0, 12.0) } else { 0.0 };
        }
        let safe_preamp = if preamp.is_finite() {
            preamp.clamp(-12.0, 12.0)
        } else {
            0.0
        };
        if let Ok(mut guard) = self.shared.eq_settings.lock() {
            *guard = EqSettings {
                enabled,
                bands: safe_bands,
                preamp: safe_preamp,
                auto_headroom,
            };
            self.shared.eq_version.fetch_add(1, Ordering::Release);
        }
    }

    pub fn poll_state(&self) -> (u8, u64, u64, u64, Option<String>) {
        let (state, track_id, pos_ms, duration_ms) = self.shared.read_snapshot(self.sample_rate);
        let err = self.shared.take_error();
        (state, track_id, pos_ms, duration_ms, err)
    }

    pub fn get_spectrum(&self) -> (Vec<f32>, f32) {
        if self.shared.playback_state.load(Ordering::Acquire) != STATE_PLAYING {
            self.clear_spectrum();
            return (vec![0.0; 44], 0.0);
        }

        let mut drained = [0.0_f32; 4096];
        let mut tail = match self.spec_tail.lock() {
            Ok(g) => g,
            Err(_) => return (vec![0.0; 44], 0.0),
        };
        if let Ok(mut cons) = self.spec_cons.lock() {
            loop {
                let n = cons.pop_slice(&mut drained);
                if n == 0 {
                    break;
                }
                for &s in &drained[..n] {
                    if tail.len() >= FFT_SIZE {
                        tail.pop_front();
                    }
                    tail.push_back(s);
                }
            }
        }
        if tail.len() < FFT_SIZE {
            return (vec![0.0; 44], 0.0);
        }
        let slice = tail.make_contiguous();
        match self.analyzer.lock() {
            Ok(mut analyzer) => analyzer.compute(slice),
            Err(_) => (vec![0.0; 44], 0.0),
        }
    }
}

impl Drop for CatAudioEngine {
    fn drop(&mut self) {
        self.shared
            .playback_state
            .store(STATE_STOPPED, Ordering::Release);
        self.shared.active_gen.fetch_add(1, Ordering::AcqRel);
        let _ = self.cmd_tx.send(DecoderCommand::Shutdown);
        if let Some(handle) = self.decoder_thread.take() {
            let _ = handle.join();
        }
    }
}

struct AudioCallbackCtx {
    shared: Arc<SharedState>,
    pcm_cons: HeapCons<StreamFrame>,
    spec_prod: HeapProd<f32>,
    eq: EqualizerProcessor,
    last_eq_version: u64,
    last_seen_gen: u32,
    smooth_volume: f32,
    cb_track_id: u64,
    cb_duration_ms: u64,
    cb_base_pos_ms: u64,
    cb_track_frames: u64,
    last_out_l: f32,
    last_out_r: f32,
    mono_buf: [f32; RT_CHUNK_FRAMES],
}

impl AudioCallbackCtx {
    fn drain_stale_frames(&mut self, active_gen: u32) {
        while let Some(front) = self.pcm_cons.try_peek().copied() {
            if front.frame_gen == active_gen {
                break;
            }
            let _ = self.pcm_cons.try_pop();
        }
    }

    fn fill_buffer<T: Sample + cpal::FromSample<f32>>(
        &mut self,
        output: &mut [T],
        out_channels: usize,
    ) {
        let active_gen = self.shared.active_gen.load(Ordering::Acquire);
        if active_gen != self.last_seen_gen {
            self.last_seen_gen = active_gen;
            self.eq.reset();
            self.drain_stale_frames(active_gen);
        }

        let target_vol = f32::from_bits(self.shared.volume_bits.load(Ordering::Acquire));
        let state = self.shared.playback_state.load(Ordering::Acquire);
        if state != STATE_PLAYING {
            self.smooth_volume += (target_vol - self.smooth_volume) * 0.05;
            let total_frames = output.len() / out_channels;
            let fade_frames = if self.last_out_l.abs() > 1e-5 || self.last_out_r.abs() > 1e-5 {
                total_frames.min(64)
            } else {
                0
            };
            for f in 0..fade_frames {
                let gain = 1.0 - ((f + 1) as f32 / fade_frames as f32);
                let l = self.last_out_l * gain;
                let r = self.last_out_r * gain;
                let base = f * out_channels;
                if out_channels == 1 {
                    output[base] = T::from_sample(0.5 * (l + r));
                } else {
                    output[base] = T::from_sample(l);
                    output[base + 1] = T::from_sample(r);
                    for ch in 2..out_channels {
                        output[base + ch] = T::EQUILIBRIUM;
                    }
                }
            }
            for s in output[fade_frames * out_channels..].iter_mut() {
                *s = T::EQUILIBRIUM;
            }
            self.last_out_l = 0.0;
            self.last_out_r = 0.0;
            return;
        }

        let cur_eq_ver = self.shared.eq_version.load(Ordering::Acquire);
        if cur_eq_ver != self.last_eq_version
            && let Ok(guard) = self.shared.eq_settings.try_lock()
        {
            self.eq.update_settings(guard.clone());
            self.last_eq_version = cur_eq_ver;
        }

        let total_frames = output.len() / out_channels;
        let mut frame_offset = 0usize;
        let mut snapshot_dirty = false;
        let mut hit_eof = false;

        while frame_offset < total_frames {
            let chunk_frames = RT_CHUNK_FRAMES.min(total_frames - frame_offset);
            let mut mono_len = 0usize;
            let mut filled = 0usize;

            while filled < chunk_frames {
                if hit_eof {
                    break;
                }
                let Some(frame) = self.pcm_cons.try_pop() else {
                    break;
                };
                if frame.frame_gen != active_gen {
                    continue;
                }
                match frame.flags {
                    FLAG_TRACK_START => {
                        self.cb_track_id = frame.track_id;
                        self.cb_duration_ms = frame.duration_ms;
                        self.cb_base_pos_ms = frame.start_pos_ms;
                        self.cb_track_frames = 0;
                        snapshot_dirty = true;
                    }
                    FLAG_EOF => {
                        hit_eof = true;
                        self.shared
                            .playback_state
                            .store(STATE_STOPPED, Ordering::Release);
                        snapshot_dirty = true;
                    }
                    _ => {
                        let (eq_l, eq_r) = self.eq.process_stereo(frame.l, frame.r);
                        self.smooth_volume += (target_vol - self.smooth_volume) * 0.015;
                        let out_l = (eq_l * self.smooth_volume).clamp(-1.0, 1.0);
                        let out_r = (eq_r * self.smooth_volume).clamp(-1.0, 1.0);
                        self.last_out_l = out_l;
                        self.last_out_r = out_r;

                        // Feed spectrum pre-volume (post-EQ) so visualizer works at low volume.
                        self.mono_buf[mono_len] = 0.5 * (eq_l + eq_r);
                        mono_len += 1;

                        let base = (frame_offset + filled) * out_channels;
                        if out_channels == 1 {
                            output[base] = T::from_sample(0.5 * (out_l + out_r));
                        } else {
                            output[base] = T::from_sample(out_l);
                            output[base + 1] = T::from_sample(out_r);
                            for ch in 2..out_channels {
                                output[base + ch] = T::EQUILIBRIUM;
                            }
                        }
                        self.cb_track_frames += 1;
                        filled += 1;
                    }
                }
            }

            if filled < chunk_frames {
                for f in filled..chunk_frames {
                    let base = (frame_offset + f) * out_channels;
                    for ch in 0..out_channels {
                        output[base + ch] = T::EQUILIBRIUM;
                    }
                }
            }

            if mono_len > 0 {
                let _ = self.spec_prod.push_slice(&self.mono_buf[..mono_len]);
                snapshot_dirty = true;
            }
            frame_offset += chunk_frames;
        }

        if snapshot_dirty
            && self.shared.active_gen.load(Ordering::Acquire) == self.last_seen_gen
        {
            self.shared.write_snapshot(
                self.cb_track_id,
                self.cb_duration_ms,
                self.cb_base_pos_ms,
                self.cb_track_frames,
            );
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn build_output_stream(
    device: &cpal::Device,
    config: &StreamConfig,
    sample_format: SampleFormat,
    out_channels: usize,
    sample_rate: u32,
    shared: Arc<SharedState>,
    pcm_cons: HeapCons<StreamFrame>,
    spec_prod: HeapProd<f32>,
) -> Result<Stream, String> {
    let err_shared = Arc::clone(&shared);
    let err_fn = move |err| {
        err_shared.set_error(format!("device:Ошибка аудиоустройства: {err}"));
    };

    let init_vol = f32::from_bits(shared.volume_bits.load(Ordering::Acquire));
    let mut ctx = AudioCallbackCtx {
        shared,
        pcm_cons,
        spec_prod,
        eq: EqualizerProcessor::new(sample_rate),
        last_eq_version: 0,
        last_seen_gen: 1,
        smooth_volume: init_vol,
        cb_track_id: 0,
        cb_duration_ms: 0,
        cb_base_pos_ms: 0,
        cb_track_frames: 0,
        last_out_l: 0.0,
        last_out_r: 0.0,
        mono_buf: [0.0; RT_CHUNK_FRAMES],
    };

    let stream = match sample_format {
        SampleFormat::F32 => device.build_output_stream(
            *config,
            move |data: &mut [f32], _| ctx.fill_buffer(data, out_channels),
            err_fn,
            None,
        ),
        SampleFormat::F64 => device.build_output_stream(
            *config,
            move |data: &mut [f64], _| ctx.fill_buffer(data, out_channels),
            err_fn,
            None,
        ),
        SampleFormat::I16 => device.build_output_stream(
            *config,
            move |data: &mut [i16], _| ctx.fill_buffer(data, out_channels),
            err_fn,
            None,
        ),
        SampleFormat::I32 => device.build_output_stream(
            *config,
            move |data: &mut [i32], _| ctx.fill_buffer(data, out_channels),
            err_fn,
            None,
        ),
        SampleFormat::U16 => device.build_output_stream(
            *config,
            move |data: &mut [u16], _| ctx.fill_buffer(data, out_channels),
            err_fn,
            None,
        ),
        other => return Err(format!("Неподдерживаемый формат аудиовыхода: {other:?}")),
    };

    stream.map_err(|e| format!("Не удалось открыть аудиопоток: {e}"))
}

struct PreopenedNext {
    path: PathBuf,
    track_id: u64,
    src: DecodedAudioSource,
}

fn decoder_loop(
    target_rate: u32,
    shared: Arc<SharedState>,
    mut pcm_prod: HeapProd<StreamFrame>,
    cmd_rx: mpsc::Receiver<DecoderCommand>,
) {
    let mut active: Option<DecodedAudioSource> = None;
    let mut active_path: Option<PathBuf> = None;
    let mut active_track_id: u64 = 0;
    let mut active_eof = false;
    let mut eof_sent = false;

    // Keep pre-opened next track separate from `active` until current track drains near EOF.
    let mut queued_next: Option<(PathBuf, u64)> = None;
    let mut preopened_next: Option<PreopenedNext> = None;
    let mut handoff_source: Option<(PathBuf, u64)> = None;

    let mut stream_gen: u32 = shared.active_gen.load(Ordering::Acquire);
    let mut pending_frames: Vec<StreamFrame> = Vec::with_capacity(8192);
    let mut pending_offset: usize = 0;
    let mut chunk_buf: Vec<f32> = Vec::with_capacity(8192);

    loop {
        loop {
            let idle = active.is_none() || (active_eof && eof_sent);
            let cmd = if idle && pending_offset >= pending_frames.len() {
                match cmd_rx.recv_timeout(Duration::from_millis(20)) {
                    Ok(c) => Some(c),
                    Err(mpsc::RecvTimeoutError::Timeout) => None,
                    Err(mpsc::RecvTimeoutError::Disconnected) => return,
                }
            } else {
                match cmd_rx.try_recv() {
                    Ok(c) => Some(c),
                    Err(mpsc::TryRecvError::Empty) => None,
                    Err(mpsc::TryRecvError::Disconnected) => return,
                }
            };

            let Some(cmd) = cmd else { break };
            match cmd {
                DecoderCommand::Shutdown => return,
                DecoderCommand::Stop => {
                    active = None;
                    active_path = None;
                    active_track_id = 0;
                    active_eof = false;
                    eof_sent = false;
                    queued_next = None;
                    preopened_next = None;
                    handoff_source = None;
                    pending_frames.clear();
                    pending_offset = 0;
                    stream_gen = shared.active_gen.load(Ordering::Acquire);
                }
                DecoderCommand::SetNext { next } => {
                    if let Some(ref pre) = preopened_next {
                        let matches = next
                            .as_ref()
                            .map(|(p, id)| *id == pre.track_id && *p == pre.path)
                            .unwrap_or(false);
                        if !matches {
                            preopened_next = None;
                        }
                    }
                    queued_next = next;
                }
                DecoderCommand::Play {
                    path,
                    track_id,
                    start_ms,
                    reply,
                } => {
                    queued_next = None;
                    preopened_next = None;
                    handoff_source = None;
                    pending_frames.clear();
                    pending_offset = 0;
                    active_eof = false;
                    eof_sent = false;
                    match DecodedAudioSource::open(&path, target_rate) {
                        Ok(mut src) => {
                            let mut actual_start = 0;
                            if start_ms > 0
                                && let Ok(ms) = src.seek(start_ms)
                            {
                                actual_start = ms;
                            }
                            let dur = src.duration_ms;
                            stream_gen = shared.active_gen.fetch_add(1, Ordering::AcqRel).wrapping_add(1);
                            shared.write_snapshot(track_id, dur, actual_start, 0);
                            shared.playback_state.store(STATE_PLAYING, Ordering::Release);
                            pending_frames.push(StreamFrame {
                                frame_gen: stream_gen,
                                track_id,
                                duration_ms: dur,
                                start_pos_ms: actual_start,
                                flags: FLAG_TRACK_START,
                                ..Default::default()
                            });
                            active = Some(src);
                            active_path = Some(path);
                            active_track_id = track_id;
                            let _ = reply.send(Ok(dur));
                        }
                        Err(e) => {
                            active = None;
                            active_path = None;
                            active_track_id = 0;
                            shared
                                .playback_state
                                .store(STATE_STOPPED, Ordering::Release);
                            let _ = reply.send(Err(e));
                        }
                    }
                }
                DecoderCommand::Seek { pos_ms, reply } => {
                    // Check which track the audio callback is currently playing.
                    let (_, cb_tid, _, _) = shared.read_snapshot(target_rate);
                    if cb_tid != 0 && cb_tid != active_track_id {
                        // Decoder already crossed into Track 2 in the last 120 ms,
                        // while the speaker is still on Track 1: revert to Track 1.
                        if let Some((orig_path, orig_id)) = handoff_source.take()
                            && let Ok(reopened) = DecodedAudioSource::open(&orig_path, target_rate)
                        {
                            if let Some(prev_path) = active_path.take() {
                                queued_next = Some((prev_path, active_track_id));
                                preopened_next = None;
                            }
                            active = Some(reopened);
                            active_path = Some(orig_path);
                            active_track_id = orig_id;
                        }
                    }

                    if let Some(src) = active.as_mut() {
                        match src.seek(pos_ms) {
                            Ok(actual_ms) => {
                                pending_frames.clear();
                                pending_offset = 0;
                                active_eof = false;
                                eof_sent = false;
                                let dur = src.duration_ms;
                                let cur_id = active_track_id;
                                stream_gen = shared.active_gen.fetch_add(1, Ordering::AcqRel).wrapping_add(1);
                                shared.write_snapshot(cur_id, dur, actual_ms, 0);
                                pending_frames.push(StreamFrame {
                                    frame_gen: stream_gen,
                                    track_id: cur_id,
                                    duration_ms: dur,
                                    start_pos_ms: actual_ms,
                                    flags: FLAG_TRACK_START,
                                    ..Default::default()
                                });
                                let _ = reply.send(Ok(actual_ms));
                            }
                            Err(e) => {
                                let _ = reply.send(Err(e));
                            }
                        }
                    } else {
                        let _ = reply.send(Err("Нет активного трека".to_string()));
                    }
                }
            }
        }

        // Pre-open queued next track ahead of time without touching `active`.
        if preopened_next.is_none()
            && let Some((ref next_path, next_id)) = queued_next
            && active.is_some()
        {
            if let Ok(next_src) = DecodedAudioSource::open(next_path, target_rate) {
                preopened_next = Some(PreopenedNext {
                    path: next_path.clone(),
                    track_id: next_id,
                    src: next_src,
                });
            } else {
                // Never abort the currently playing track because the next file is corrupt;
                // let Python resolve/fallback when current track naturally ends.
                queued_next = None;
            }
        }

        // Flush pending frames into ring buffer without overwriting.
        if pending_offset < pending_frames.len() {
            let pushed = pcm_prod.push_slice(&pending_frames[pending_offset..]);
            pending_offset += pushed;
            if pending_offset < pending_frames.len() {
                thread::sleep(Duration::from_millis(5));
                continue;
            }
            pending_frames.clear();
            pending_offset = 0;
        }

        if active_eof {
            if !eof_sent {
                // If we have a valid preopened next track, wait until <= 150ms remain in RB
                // so queue edits / seeks stay crisp right up to the transition.
                if let Some(pre) = preopened_next.take() {
                    let still_matches = queued_next
                        .as_ref()
                        .map(|(p, id)| *id == pre.track_id && *p == pre.path)
                        .unwrap_or(false);
                    if still_matches {
                        let low_water = (target_rate as usize) / 7;
                        if pcm_prod.occupied_len() > low_water {
                            preopened_next = Some(pre);
                            thread::sleep(Duration::from_millis(10));
                            continue;
                        }
                        queued_next = None;
                        if let (Some(p), tid) = (active_path.clone(), active_track_id) {
                            handoff_source = Some((p, tid));
                        }
                        let dur = pre.src.duration_ms;
                        let start_frame = StreamFrame {
                            frame_gen: stream_gen,
                            track_id: pre.track_id,
                            duration_ms: dur,
                            start_pos_ms: 0,
                            flags: FLAG_TRACK_START,
                            ..Default::default()
                        };
                        pending_frames.clear();
                        pending_frames.push(start_frame);
                        pending_offset = 0;
                        active = Some(pre.src);
                        active_path = Some(pre.path);
                        active_track_id = pre.track_id;
                        active_eof = false;
                        eof_sent = false;
                        continue;
                    }
                }

                pending_frames.clear();
                pending_frames.push(StreamFrame {
                    frame_gen: stream_gen,
                    flags: FLAG_EOF,
                    ..Default::default()
                });
                pending_offset = 0;
                eof_sent = true;
            }
            continue;
        }

        if let Some(src) = active.as_mut() {
            match src.next_stereo_chunk(&mut chunk_buf) {
                Ok(true) => {
                    pending_frames.clear();
                    pending_frames.reserve(chunk_buf.len() / 2);
                    for pair in chunk_buf.as_chunks::<2>().0 {
                        pending_frames.push(StreamFrame {
                            l: pair[0],
                            r: pair[1],
                            frame_gen: stream_gen,
                            flags: FLAG_AUDIO,
                            ..Default::default()
                        });
                    }
                    pending_offset = 0;
                }
                Ok(false) => {
                    active_eof = true;
                }
                Err(e) => {
                    shared.set_error(e);
                    active_eof = true;
                    queued_next = None;
                    preopened_next = None;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seqlock_and_cas_pause_resume_protect_stopped_state() {
        let shared = SharedState::new();
        assert_eq!(shared.playback_state.load(Ordering::Acquire), STATE_STOPPED);
        // Pause while stopped must NOT resurrect STATE_PAUSED.
        let _ = shared.playback_state.compare_exchange(
            STATE_PLAYING,
            STATE_PAUSED,
            Ordering::AcqRel,
            Ordering::Acquire,
        );
        assert_eq!(shared.playback_state.load(Ordering::Acquire), STATE_STOPPED);

        shared.write_snapshot(42, 5000, 1000, 48000);
        let (st, tid, pos, dur) = shared.read_snapshot(48000);
        assert_eq!((st, tid, pos, dur), (STATE_STOPPED, 42, 2000, 5000));
    }
}
