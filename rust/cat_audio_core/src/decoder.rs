use rubato::audioadapter_buffers::direct::InterleavedSlice;
use rubato::{
    Async, FixedAsync, Resampler, SincInterpolationParameters, SincInterpolationType, WindowFunction,
};
use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use symphonia::core::codecs::audio::{AudioDecoder, AudioDecoderOptions};
use symphonia::core::codecs::CodecParameters;
use symphonia::core::errors::Error as SymphoniaError;
use symphonia::core::formats::probe::Hint;
use symphonia::core::formats::{FormatOptions, FormatReader, SeekMode, SeekTo, TrackType};
use symphonia::core::io::{MediaSourceStream, MediaSourceStreamOptions};
use symphonia::core::meta::MetadataOptions;
use symphonia::core::units::{Time, TimeBase};

pub struct DecodedAudioSource {
    format: Box<dyn FormatReader>,
    decoder: Box<dyn AudioDecoder>,
    track_id: u32,
    time_base: Option<TimeBase>,
    pub src_rate: u32,
    pub target_rate: u32,
    pub duration_ms: u64,
    resampler: Option<Async<f32>>,
    resample_in_stereo: Vec<f32>,
    resample_out_vec: Vec<f32>,
    raw_interleaved: Vec<f32>,
    eof_reached: bool,
    flushed: bool,
}

impl DecodedAudioSource {
    pub fn open(path: &Path, target_rate: u32) -> Result<Self, String> {
        let file = File::open(path).map_err(|e| format!("Не удалось открыть файл: {e}"))?;
        let mss = MediaSourceStream::new(Box::new(file), MediaSourceStreamOptions::default());

        let mut hint = Hint::new();
        if let Some(ext) = path.extension().and_then(|s| s.to_str()) {
            hint.with_extension(ext);
        }

        let format = symphonia::default::get_probe()
            .probe(
                &hint,
                mss,
                FormatOptions::default(),
                MetadataOptions::default(),
            )
            .map_err(|e| format!("Не удалось распознать аудиоформат: {e}"))?;

        let track = format
            .default_track(TrackType::Audio)
            .ok_or_else(|| "Аудиодорожка не найдена".to_string())?;
        let track_id = track.id;
        let time_base = track.time_base;

        let audio_params = match &track.codec_params {
            Some(CodecParameters::Audio(p)) => p.clone(),
            _ => return Err("Отсутствуют параметры аудиокодека".to_string()),
        };

        let src_rate = audio_params
            .sample_rate
            .ok_or_else(|| "Неизвестная частота дискретизации".to_string())?;

        let mut duration_ms = match (time_base, track.duration) {
            (Some(tb), Some(dur)) => tb
                .calc_duration(dur)
                .map(|t| t.as_millis().max(0) as u64)
                .unwrap_or(0),
            _ => 0,
        };
        if (duration_ms == 0 || duration_ms <= 35_000)
            && let Some(frag_ms) = fmp4_duration_ms(path)
            && frag_ms > duration_ms
        {
            duration_ms = frag_ms;
        }

        let dec_opts = AudioDecoderOptions::default().gapless(true);
        let decoder = symphonia::default::get_codecs()
            .make_audio_decoder(&audio_params, &dec_opts)
            .map_err(|e| format!("Неподдерживаемый аудиокодек: {e}"))?;

        let (resampler, resample_out_vec) = if src_rate != target_rate {
            let params = SincInterpolationParameters {
                sinc_len: 128,
                f_cutoff: Some(0.95),
                oversampling_factor: 128,
                interpolation: SincInterpolationType::Linear,
                window: WindowFunction::BlackmanHarris2,
            };
            let ratio = target_rate as f64 / src_rate as f64;
            let r = Async::<f32>::new_sinc(ratio, 1.05, &params, 1024, 2, FixedAsync::Input)
                .map_err(|e| format!("Ошибка создания ресемплера: {e}"))?;
            let out_vec = vec![0.0_f32; r.output_frames_max() * 2];
            (Some(r), out_vec)
        } else {
            (None, Vec::new())
        };

        Ok(Self {
            format,
            decoder,
            track_id,
            time_base,
            src_rate,
            target_rate,
            duration_ms,
            resampler,
            resample_in_stereo: Vec::with_capacity(8192),
            resample_out_vec,
            raw_interleaved: Vec::with_capacity(8192),
            eof_reached: false,
            flushed: false,
        })
    }

    pub fn seek(&mut self, pos_ms: u64) -> Result<u64, String> {
        let clamped = if self.duration_ms > 0 {
            pos_ms.min(self.duration_ms.saturating_sub(1))
        } else {
            pos_ms
        };
        let seeked = self
            .format
            .seek(
                SeekMode::Accurate,
                SeekTo::Time {
                    time: Time::from_millis_u64(clamped),
                    track_id: Some(self.track_id),
                },
            )
            .map_err(|e| format!("Ошибка перемотки: {e}"))?;

        self.decoder.reset();
        if let Some(r) = self.resampler.as_mut() {
            r.reset();
        }
        self.resample_in_stereo.clear();
        self.raw_interleaved.clear();
        self.eof_reached = false;
        self.flushed = false;

        let actual_ms = self
            .time_base
            .and_then(|tb| tb.calc_time(seeked.actual_ts))
            .map(|t| t.as_millis().max(0) as u64)
            .unwrap_or(clamped);
        Ok(actual_ms)
    }

    /// Decode next chunk of stereo interleaved `f32` samples at `self.target_rate`.
    /// Returns `Ok(false)` on clean EOF.
    pub fn next_stereo_chunk(&mut self, out_stereo: &mut Vec<f32>) -> Result<bool, String> {
        out_stereo.clear();
        if self.flushed {
            return Ok(false);
        }

        while out_stereo.is_empty() {
            if !self.eof_reached {
                match self.format.next_packet() {
                    Ok(Some(packet)) => {
                        if packet.track_id != self.track_id {
                            continue;
                        }
                        match self.decoder.decode(&packet) {
                            Ok(decoded) => {
                                let frames = decoded.frames();
                                if frames == 0 {
                                    continue;
                                }
                                let ch = decoded.spec().channels().count().max(1);
                                let mut raw = std::mem::take(&mut self.raw_interleaved);
                                raw.clear();
                                decoded.copy_to_vec_interleaved::<f32>(&mut raw);
                                let res = self.push_interleaved_to_stereo(&raw, ch, out_stereo);
                                self.raw_interleaved = raw;
                                res?;
                            }
                            Err(SymphoniaError::DecodeError(_)) => {
                                // Skip single corrupted frame.
                                continue;
                            }
                            Err(SymphoniaError::ResetRequired) => {
                                self.decoder.reset();
                                continue;
                            }
                            Err(e) => return Err(format!("Ошибка декодирования: {e}")),
                        }
                    }
                    Ok(None) => {
                        self.eof_reached = true;
                        self.flush_resampler(out_stereo)?;
                        return Ok(!out_stereo.is_empty());
                    }
                    Err(SymphoniaError::IoError(e))
                        if e.kind() == std::io::ErrorKind::UnexpectedEof =>
                    {
                        self.eof_reached = true;
                        self.flush_resampler(out_stereo)?;
                        return Ok(!out_stereo.is_empty());
                    }
                    Err(SymphoniaError::ResetRequired) => {
                        self.decoder.reset();
                        continue;
                    }
                    Err(e) => return Err(format!("Ошибка чтения контейнера: {e}")),
                }
            } else {
                self.flush_resampler(out_stereo)?;
                return Ok(!out_stereo.is_empty());
            }
        }
        Ok(true)
    }

    fn push_interleaved_to_stereo(
        &mut self,
        raw: &[f32],
        ch: usize,
        out_stereo: &mut Vec<f32>,
    ) -> Result<(), String> {
        let frames = raw.len() / ch;
        if frames == 0 {
            return Ok(());
        }

        let target: &mut Vec<f32> = if self.resampler.is_some() {
            &mut self.resample_in_stereo
        } else {
            &mut *out_stereo
        };

        target.reserve(frames * 2);
        if ch == 1 {
            for &s in &raw[..frames] {
                target.push(s);
                target.push(s);
            }
        } else if ch == 2 {
            target.extend_from_slice(&raw[..frames * 2]);
        } else {
            // Downmix multi-channel (e.g. Quad/5.1/7.1) preserving center and surround energy.
            const INV_SQRT2: f32 = std::f32::consts::FRAC_1_SQRT_2;
            for frame in raw.chunks_exact(ch) {
                let mut l = frame[0];
                let mut r = frame[1];
                if ch == 4 {
                    // Quad: FL(0), FR(1), BL(2), BR(3)
                    l = (l + frame[2] * 0.5) * 0.667;
                    r = (r + frame[3] * 0.5) * 0.667;
                } else {
                    if ch >= 3 {
                        let c = frame[2] * INV_SQRT2;
                        l += c;
                        r += c;
                    }
                    if ch >= 6 {
                        // Standard 5.1/7.1: FL(0), FR(1), FC(2), LFE(3), BL/SL(4), BR/SR(5)...
                        l += frame[4] * INV_SQRT2;
                        r += frame[5] * INV_SQRT2;
                        if ch >= 8 {
                            l += frame[6] * 0.5;
                            r += frame[7] * 0.5;
                            l *= 0.5;
                            r *= 0.5;
                        } else {
                            l *= 0.58;
                            r *= 0.58;
                        }
                    } else if ch >= 5 {
                        l = (l + frame[3] * 0.5) * 0.58;
                        r = (r + frame[4] * 0.5) * 0.58;
                    }
                }
                target.push(l.clamp(-1.0, 1.0));
                target.push(r.clamp(-1.0, 1.0));
            }
        }

        if let Some(resampler) = self.resampler.as_mut() {
            let out_cap_frames = resampler.output_frames_max();
            if self.resample_out_vec.len() < out_cap_frames * 2 {
                self.resample_out_vec.resize(out_cap_frames * 2, 0.0);
            }
            while self.resample_in_stereo.len() / 2 >= resampler.input_frames_next() {
                let needed = resampler.input_frames_next();
                let sample_count = needed * 2;
                let out_frames = {
                    let in_buf = InterleavedSlice::new(&self.resample_in_stereo[..sample_count], 2, needed)
                        .map_err(|e| format!("Ошибка входного буфера ресемплера: {e:?}"))?;
                    let mut out_buf = InterleavedSlice::new_mut(&mut self.resample_out_vec, 2, out_cap_frames)
                        .map_err(|e| format!("Ошибка выходного буфера ресемплера: {e:?}"))?;
                    let (_in_used, out_frames) = resampler
                        .process_into_buffer(&in_buf, &mut out_buf, None)
                        .map_err(|e| format!("Ошибка ресемплинга: {e}"))?;
                    out_frames
                };
                self.resample_in_stereo.drain(..sample_count);
                out_stereo.extend_from_slice(&self.resample_out_vec[..out_frames * 2]);
            }
        }
        Ok(())
    }

    fn flush_resampler(&mut self, out_stereo: &mut Vec<f32>) -> Result<(), String> {
        self.flushed = true;
        let Some(resampler) = self.resampler.as_mut() else {
            return Ok(());
        };
        let remaining_frames = self.resample_in_stereo.len() / 2;
        if remaining_frames == 0 {
            return Ok(());
        }
        let needed = resampler.input_frames_next();
        let out_cap_frames = resampler.output_frames_max();
        if self.resample_out_vec.len() < out_cap_frames * 2 {
            self.resample_out_vec.resize(out_cap_frames * 2, 0.0);
        }
        self.resample_in_stereo.resize(needed * 2, 0.0);
        let in_buf = InterleavedSlice::new(&self.resample_in_stereo[..needed * 2], 2, needed)
            .map_err(|e| format!("Ошибка flush буфера ресемплера: {e:?}"))?;
        let mut out_buf = InterleavedSlice::new_mut(&mut self.resample_out_vec, 2, out_cap_frames)
            .map_err(|e| format!("Ошибка flush выходного буфера: {e:?}"))?;
        let indexing = rubato::Indexing {
            partial_len: Some(remaining_frames),
            ..Default::default()
        };
        let (_in_used, out_frames) = resampler
            .process_into_buffer(&in_buf, &mut out_buf, Some(&indexing))
            .map_err(|e| format!("Ошибка flush ресемплинга: {e}"))?;
        self.resample_in_stereo.clear();
        let expected_out = ((remaining_frames as f64)
            * (self.target_rate as f64 / self.src_rate as f64))
            .ceil() as usize;
        let valid_frames = out_frames.min(expected_out);
        out_stereo.extend_from_slice(&self.resample_out_vec[..valid_frames * 2]);
        Ok(())
    }
}

fn read_be_u32(b: &[u8]) -> Option<u32> {
    b.get(0..4).map(|s| u32::from_be_bytes([s[0], s[1], s[2], s[3]]))
}

fn read_be_u64(b: &[u8]) -> Option<u64> {
    b.get(0..8).map(|s| u64::from_be_bytes([s[0], s[1], s[2], s[3], s[4], s[5], s[6], s[7]]))
}

#[derive(Default)]
struct TrakInfo {
    track_id: Option<u32>,
    timescale: Option<u32>,
    is_soun: bool,
    has_hdlr: bool,
}

fn parse_trak_box(buf: &[u8], info: &mut TrakInfo) {
    let mut off = 0usize;
    while off + 8 <= buf.len() {
        let size32 = u32::from_be_bytes([buf[off], buf[off + 1], buf[off + 2], buf[off + 3]]) as usize;
        let kind = &buf[off + 4..off + 8];
        let (hdr, box_len) = if size32 == 1 && off + 16 <= buf.len() {
            let s64 = read_be_u64(&buf[off + 8..off + 16]).unwrap_or(0) as usize;
            (16usize, s64)
        } else if size32 == 0 {
            (8usize, buf.len() - off)
        } else {
            (8usize, size32)
        };
        if box_len < hdr || off + box_len > buf.len() {
            break;
        }
        let payload = &buf[off + hdr..off + box_len];
        match kind {
            b"mdia" => parse_trak_box(payload, info),
            b"tkhd" => {
                if !payload.is_empty() {
                    let id_off = if payload[0] == 1 { 20 } else { 12 };
                    if let Some(tid) = payload.get(id_off..id_off + 4).and_then(read_be_u32)
                        && tid > 0
                    {
                        info.track_id = Some(tid);
                    }
                }
            }
            b"hdlr" => {
                if let Some(sub) = payload.get(8..12) {
                    info.has_hdlr = true;
                    if sub == b"soun" {
                        info.is_soun = true;
                    }
                }
            }
            b"mdhd" if !payload.is_empty() => {
                let ts_off = if payload[0] == 1 { 20 } else { 12 };
                if let Some(ts) = payload.get(ts_off..ts_off + 4).and_then(read_be_u32)
                    && ts > 0
                {
                    info.timescale = Some(ts);
                }
            }
            _ => {}
        }
        off += box_len;
    }
}

fn parse_mvex_trex(buf: &[u8], trex_list: &mut Vec<(u32, u32)>) {
    let mut off = 0usize;
    while off + 8 <= buf.len() {
        let size32 = u32::from_be_bytes([buf[off], buf[off + 1], buf[off + 2], buf[off + 3]]) as usize;
        let kind = &buf[off + 4..off + 8];
        let (hdr, box_len) = if size32 == 1 && off + 16 <= buf.len() {
            let s64 = read_be_u64(&buf[off + 8..off + 16]).unwrap_or(0) as usize;
            (16usize, s64)
        } else if size32 == 0 {
            (8usize, buf.len() - off)
        } else {
            (8usize, size32)
        };
        if box_len < hdr || off + box_len > buf.len() {
            break;
        }
        let payload = &buf[off + hdr..off + box_len];
        if kind == b"trex"
            && let (Some(tid), Some(d)) = (
                payload.get(4..8).and_then(read_be_u32),
                payload.get(12..16).and_then(read_be_u32),
            )
            && d > 0
        {
            trex_list.push((tid, d));
        }
        off += box_len;
    }
}

fn parse_moov_timing(
    buf: &[u8],
    timescale: &mut Option<u32>,
    target_track_id: &mut Option<u32>,
    default_dur: &mut u32,
) {
    let mut off = 0usize;
    let mut traks: Vec<TrakInfo> = Vec::new();
    let mut trex_list: Vec<(u32, u32)> = Vec::new();

    while off + 8 <= buf.len() {
        let size32 = u32::from_be_bytes([buf[off], buf[off + 1], buf[off + 2], buf[off + 3]]) as usize;
        let kind = &buf[off + 4..off + 8];
        let (hdr, box_len) = if size32 == 1 && off + 16 <= buf.len() {
            let s64 = read_be_u64(&buf[off + 8..off + 16]).unwrap_or(0) as usize;
            (16usize, s64)
        } else if size32 == 0 {
            (8usize, buf.len() - off)
        } else {
            (8usize, size32)
        };
        if box_len < hdr || off + box_len > buf.len() {
            break;
        }
        let payload = &buf[off + hdr..off + box_len];
        match kind {
            b"trak" => {
                let mut info = TrakInfo::default();
                parse_trak_box(payload, &mut info);
                traks.push(info);
            }
            b"mvex" => parse_mvex_trex(payload, &mut trex_list),
            _ => {}
        }
        off += box_len;
    }

    let chosen = traks
        .iter()
        .find(|t| t.is_soun && t.timescale.is_some())
        .or_else(|| traks.iter().find(|t| !t.has_hdlr && t.timescale.is_some()));
    if let Some(trak) = chosen {
        *timescale = trak.timescale;
        *target_track_id = trak.track_id;
    }
    if let Some(tid) = *target_track_id {
        if let Some(&(_, d)) = trex_list.iter().find(|&&(t, _)| t == tid) {
            *default_dur = d;
        }
    } else if let Some(&(_, d)) = trex_list.first() {
        *default_dur = d;
    }
}

fn parse_traf_ticks(buf: &[u8], target_track_id: Option<u32>, trex_default_dur: u32) -> u64 {
    let mut off = 0usize;
    let mut traf_ticks: u64 = 0;
    let mut traf_track_id: Option<u32> = None;
    let mut tfhd_default_dur: u32 = trex_default_dur;

    while off + 8 <= buf.len() {
        let size32 = u32::from_be_bytes([buf[off], buf[off + 1], buf[off + 2], buf[off + 3]]) as usize;
        let kind = &buf[off + 4..off + 8];
        let (hdr, box_len) = if size32 == 1 && off + 16 <= buf.len() {
            let s64 = read_be_u64(&buf[off + 8..off + 16]).unwrap_or(0) as usize;
            (16usize, s64)
        } else if size32 == 0 {
            (8usize, buf.len() - off)
        } else {
            (8usize, size32)
        };
        if box_len < hdr || off + box_len > buf.len() {
            break;
        }
        let payload = &buf[off + hdr..off + box_len];
        match kind {
            b"tfhd" => {
                if let Some(flags_raw) = payload.get(0..4).and_then(read_be_u32) {
                    traf_track_id = payload.get(4..8).and_then(read_be_u32);
                    let flags = flags_raw & 0x00ff_ffff;
                    let mut pos = 8usize; // fullbox(4) + track_id(4)
                    if flags & 0x000001 != 0 { pos += 8; } // base-data-offset
                    if flags & 0x000002 != 0 { pos += 4; } // sample-desc-idx
                    if flags & 0x000008 != 0
                        && let Some(d) = payload.get(pos..pos + 4).and_then(read_be_u32)
                    {
                        tfhd_default_dur = d;
                    }
                }
            }
            b"trun" => {
                if let (Some(flags_raw), Some(count)) = (
                    payload.get(0..4).and_then(read_be_u32),
                    payload.get(4..8).and_then(read_be_u32),
                ) {
                    let flags = flags_raw & 0x00ff_ffff;
                    let mut pos = 8usize;
                    if flags & 0x000001 != 0 { pos += 4; } // data-offset
                    if flags & 0x000004 != 0 { pos += 4; } // first-sample-flags
                    let has_dur = flags & 0x000100 != 0;
                    if !has_dur {
                        traf_ticks += (count as u64) * (tfhd_default_dur as u64);
                    } else {
                        let stride = 4
                            + if flags & 0x000200 != 0 { 4 } else { 0 }
                            + if flags & 0x000400 != 0 { 4 } else { 0 }
                            + if flags & 0x000800 != 0 { 4 } else { 0 };
                        for _ in 0..count {
                            if let Some(d) = payload.get(pos..pos + 4).and_then(read_be_u32) {
                                traf_ticks += d as u64;
                            } else {
                                break;
                            }
                            pos += stride;
                        }
                    }
                }
            }
            _ => {}
        }
        off += box_len;
    }

    if let (Some(want), Some(got)) = (target_track_id, traf_track_id)
        && want != got
    {
        return 0;
    }
    traf_ticks
}

fn parse_moof_ticks(buf: &[u8], target_track_id: Option<u32>, trex_default_dur: u32) -> u64 {
    let mut off = 0usize;
    let mut total_ticks: u64 = 0;

    while off + 8 <= buf.len() {
        let size32 = u32::from_be_bytes([buf[off], buf[off + 1], buf[off + 2], buf[off + 3]]) as usize;
        let kind = &buf[off + 4..off + 8];
        let (hdr, box_len) = if size32 == 1 && off + 16 <= buf.len() {
            let s64 = read_be_u64(&buf[off + 8..off + 16]).unwrap_or(0) as usize;
            (16usize, s64)
        } else if size32 == 0 {
            (8usize, buf.len() - off)
        } else {
            (8usize, size32)
        };
        if box_len < hdr || off + box_len > buf.len() {
            break;
        }
        let payload = &buf[off + hdr..off + box_len];
        if kind == b"traf" {
            total_ticks += parse_traf_ticks(payload, target_track_id, trex_default_dur);
        }
        off += box_len;
    }
    total_ticks
}

/// Computes exact duration in milliseconds for fragmented MP4 (HLS fMP4) files
/// where `moov` header reports only 0 or the first fragment's duration.
fn fmp4_duration_ms(path: &Path) -> Option<u64> {
    let mut file = File::open(path).ok()?;
    let file_len = file.metadata().ok()?.len();
    let mut magic = [0u8; 8];
    file.read_exact(&mut magic).ok()?;
    if &magic[4..8] != b"ftyp" && &magic[4..8] != b"styp" {
        return None;
    }
    file.seek(SeekFrom::Start(0)).ok()?;

    let mut pos: u64 = 0;
    let mut timescale: Option<u32> = None;
    let mut target_track_id: Option<u32> = None;
    let mut default_dur: u32 = 0;
    let mut total_ticks: u64 = 0;
    let mut moof_count: u64 = 0;

    while pos + 8 <= file_len {
        file.seek(SeekFrom::Start(pos)).ok()?;
        let mut hdr = [0u8; 8];
        if file.read_exact(&mut hdr).is_err() {
            break;
        }
        let size32 = u32::from_be_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]) as u64;
        let kind = [hdr[4], hdr[5], hdr[6], hdr[7]];
        let (hdr_len, box_len) = if size32 == 1 {
            let mut ext = [0u8; 8];
            file.read_exact(&mut ext).ok()?;
            (16u64, u64::from_be_bytes(ext))
        } else if size32 == 0 {
            (8u64, file_len - pos)
        } else {
            (8u64, size32)
        };
        if box_len < hdr_len || pos + box_len > file_len {
            break;
        }
        let payload_len = box_len - hdr_len;
        if (&kind == b"moov" || &kind == b"moof") && payload_len <= 8 * 1024 * 1024 {
            let mut buf = vec![0u8; payload_len as usize];
            if file.read_exact(&mut buf).is_ok() {
                if &kind == b"moov" {
                    parse_moov_timing(&buf, &mut timescale, &mut target_track_id, &mut default_dur);
                } else {
                    moof_count += 1;
                    total_ticks += parse_moof_ticks(&buf, target_track_id, default_dur);
                }
            }
        }
        pos += box_len;
    }

    let ts = timescale?;
    if moof_count == 0 || total_ticks == 0 {
        return None;
    }
    Some((total_ticks * 1000) / (ts as u64))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_path(name: &str) -> std::path::PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!("cat_dec_{nanos}_{name}"))
    }

    fn write_wav(path: &Path, channels: u16, sample_rate: u32, frames: usize, amp: f32) {
        let mut data = Vec::with_capacity(44 + frames * channels as usize * 2);
        let data_bytes = (frames * channels as usize * 2) as u32;
        data.extend_from_slice(b"RIFF");
        data.extend_from_slice(&(36 + data_bytes).to_le_bytes());
        data.extend_from_slice(b"WAVE");
        data.extend_from_slice(b"fmt ");
        data.extend_from_slice(&16_u32.to_le_bytes());
        data.extend_from_slice(&1_u16.to_le_bytes());
        data.extend_from_slice(&channels.to_le_bytes());
        data.extend_from_slice(&sample_rate.to_le_bytes());
        data.extend_from_slice(&(sample_rate * channels as u32 * 2).to_le_bytes());
        data.extend_from_slice(&(channels * 2).to_le_bytes());
        data.extend_from_slice(&16_u16.to_le_bytes());
        data.extend_from_slice(b"data");
        data.extend_from_slice(&data_bytes.to_le_bytes());

        for i in 0..frames {
            let s = (amp * (2.0 * std::f32::consts::PI * 220.0 * i as f32 / sample_rate as f32).sin() * 32000.0) as i16;
            for ch in 0..channels {
                // For 6ch test, put signal only on center channel (index 2) to verify downmix preserves center!
                let v = if channels == 6 && ch != 2 { 0 } else { s };
                data.extend_from_slice(&v.to_le_bytes());
            }
        }
        let mut f = File::create(path).unwrap();
        f.write_all(&data).unwrap();
    }

    #[test]
    fn mono_and_short_file_resample_cleanly() {
        let p = temp_path("mono_short.wav");
        write_wav(&p, 1, 22050, 300, 0.5);
        let mut src = DecodedAudioSource::open(&p, 48000).unwrap();
        let mut out = Vec::new();
        let mut total_samples = 0;
        while src.next_stereo_chunk(&mut out).unwrap() {
            assert!(out.iter().all(|s| s.is_finite()));
            total_samples += out.len();
        }
        assert!(total_samples > 600);
        assert!(!src.next_stereo_chunk(&mut out).unwrap());
        let _ = std::fs::remove_file(&p);
    }

    #[test]
    fn multichannel_downmix_preserves_center_channel() {
        let p = temp_path("six_ch.wav");
        write_wav(&p, 6, 48000, 1024, 0.8);
        let mut src = DecodedAudioSource::open(&p, 48000).unwrap();
        let mut out = Vec::new();
        let mut peak = 0.0_f32;
        while src.next_stereo_chunk(&mut out).unwrap() {
            for &s in &out {
                peak = peak.max(s.abs());
            }
        }
        assert!(peak > 0.3, "Center channel energy was dropped (peak={peak})");
        let _ = std::fs::remove_file(&p);
    }

    #[test]
    fn corrupt_file_returns_err() {
        let p = temp_path("corrupt.mp3");
        std::fs::write(&p, b"not-an-audio-file").unwrap();
        assert!(DecodedAudioSource::open(&p, 48000).is_err());
        let _ = std::fs::remove_file(&p);
    }

    fn make_box(kind: &[u8; 4], payload: &[u8]) -> Vec<u8> {
        let size = (8 + payload.len()) as u32;
        let mut out = Vec::with_capacity(size as usize);
        out.extend_from_slice(&size.to_be_bytes());
        out.extend_from_slice(kind);
        out.extend_from_slice(payload);
        out
    }

    #[test]
    fn fmp4_duration_sums_multiple_moof_fragments() {
        // Build minimal ftyp + moov(mdhd timescale=48000, mvex/trex default_dur=1024) + 3 moofs (each 48000 ticks = 1000ms)
        let ftyp = make_box(b"ftyp", b"isom\x00\x00\x02\x00isom");
        let mut mdhd_body = vec![0u8; 24];
        mdhd_body[12..16].copy_from_slice(&48000u32.to_be_bytes());
        let mdhd = make_box(b"mdhd", &mdhd_body);
        let mdia = make_box(b"mdia", &mdhd);
        let trak = make_box(b"trak", &mdia);

        let mut trex_body = vec![0u8; 24];
        trex_body[12..16].copy_from_slice(&1024u32.to_be_bytes());
        let trex = make_box(b"trex", &trex_body);
        let mvex = make_box(b"mvex", &trex);
        let mut moov_payload = Vec::new();
        moov_payload.extend_from_slice(&trak);
        moov_payload.extend_from_slice(&mvex);
        let moov = make_box(b"moov", &moov_payload);

        let mut trun_body = vec![0u8; 8];
        // sample_count = 48 (48 * 1024 = 49152 ticks per moof -> 1024 ms)
        trun_body[4..8].copy_from_slice(&48u32.to_be_bytes());
        let trun = make_box(b"trun", &trun_body);
        let traf = make_box(b"traf", &trun);
        let moof = make_box(b"moof", &traf);
        let mdat = make_box(b"mdat", &[0u8; 64]);

        let p = temp_path("frag.m4a");
        let mut data = Vec::new();
        data.extend_from_slice(&ftyp);
        data.extend_from_slice(&moov);
        for _ in 0..3 {
            data.extend_from_slice(&moof);
            data.extend_from_slice(&mdat);
        }
        std::fs::write(&p, &data).unwrap();

        let ms = fmp4_duration_ms(&p).expect("should compute fragmented mp4 duration");
        assert_eq!(ms, 3072);
        let _ = std::fs::remove_file(&p);
    }
}
