use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{BufWriter, Read, Write};
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::Mutex;
use std::time::Duration;
use url::Url;

const MIN_AUDIO_BYTES: u64 = 8192;
const MAX_PLAYLIST_BYTES: u64 = 4 * 1024 * 1024;
const MAX_TOTAL_HLS_BYTES: u64 = 128 * 1024 * 1024;
const USER_AGENT: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";

fn build_agent(proxy: Option<&str>) -> Result<ureq::Agent, String> {
    let mut builder = ureq::Agent::config_builder()
        .timeout_connect(Some(Duration::from_secs(5)))
        .timeout_recv_response(Some(Duration::from_secs(10)))
        .timeout_per_read(Some(Duration::from_secs(15)))
        .timeout_recv_body(Some(Duration::from_secs(300)))
        .user_agent(USER_AGENT);

    if let Some(p) = proxy {
        let trimmed = p.trim();
        if !trimmed.is_empty() {
            let parsed = ureq::Proxy::new(trimmed)
                .map_err(|e| format!("Некорректный proxy '{trimmed}': {e}"))?;
            builder = builder.proxy(Some(parsed));
        }
    }
    Ok(builder.build().into())
}

fn fetch_bytes(agent: &ureq::Agent, url: &str, max_bytes: u64) -> Result<Vec<u8>, String> {
    let mut resp = agent
        .get(url)
        .call()
        .map_err(|e| format!("HTTP ошибка для {url}: {e}"))?;
    let mut reader = resp.body_mut().as_reader().take(max_bytes + 1);
    let mut buf = Vec::new();
    reader
        .read_to_end(&mut buf)
        .map_err(|e| format!("Ошибка чтения ответа {url}: {e}"))?;
    if buf.len() as u64 > max_bytes {
        return Err(format!("Слишком большой ответ от {url}"));
    }
    Ok(buf)
}

fn join_url(base: &str, rel: &str) -> Result<String, String> {
    let base_url = Url::parse(base).map_err(|e| format!("Некорректный URL '{base}': {e}"))?;
    let joined = base_url
        .join(rel)
        .map_err(|e| format!("Некорректный относительный URL '{rel}': {e}"))?;
    Ok(joined.to_string())
}

fn parse_hls_segments(playlist_url: &str, text: &str) -> Result<Vec<String>, String> {
    let mut segments = Vec::new();
    for raw_line in text.lines() {
        let line = raw_line.trim();
        if line.is_empty() {
            continue;
        }
        if let Some(rest) = line.strip_prefix("#EXT-X-KEY:") {
            let is_none = rest
                .split(',')
                .any(|part| part.trim().eq_ignore_ascii_case("METHOD=NONE"));
            if !is_none {
                return Err("Зашифрованный HLS-поток (#EXT-X-KEY) не поддерживается".to_string());
            }
        } else if let Some(rest) = line.strip_prefix("#EXT-X-MAP:URI=") {
            if let Some(quoted) = rest.split('"').nth(1) {
                segments.push(join_url(playlist_url, quoted)?);
            }
        } else if !line.starts_with('#') {
            segments.push(join_url(playlist_url, line)?);
        }
    }
    Ok(segments)
}

fn select_hls_variant(text: &str) -> Option<String> {
    let mut best_bw: u64 = 0;
    let mut best_rel: Option<String> = None;
    let mut first_rel: Option<String> = None;
    let mut pending_bw: Option<u64> = None;
    for raw_line in text.lines() {
        let trimmed = raw_line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Some(attrs) = trimmed.strip_prefix("#EXT-X-STREAM-INF:") {
            let mut bw = None;
            for part in attrs.split(',') {
                if let Some(val) = part.trim().strip_prefix("BANDWIDTH=")
                    && let Ok(parsed) = val.trim_matches('"').parse::<u64>()
                {
                    bw = Some(parsed);
                }
            }
            pending_bw = bw;
        } else if !trimmed.starts_with('#') {
            if first_rel.is_none() {
                first_rel = Some(trimmed.to_string());
            }
            if let Some(bw) = pending_bw.take()
                && (best_rel.is_none() || bw > best_bw)
            {
                best_bw = bw;
                best_rel = Some(trimmed.to_string());
            }
        }
    }
    best_rel.or(first_rel)
}

fn validate_audio_header(header: &[u8]) -> Result<(), String> {
    if header.starts_with(b"#EXTM3U")
        || header.starts_with(b"<!DOCTYPE")
        || header.starts_with(b"<html")
        || header.starts_with(b"{\"")
        || header.windows(4).any(|w| w == b"pssh" || w == b"sinf")
    {
        return Err("Получен неаудио-контент (HTML/JSON/DRM)".to_string());
    }
    Ok(())
}

fn download_hls_to_cache(
    agent: &ureq::Agent,
    url: &str,
    initial_text: Option<String>,
    tmp: &Path,
) -> Result<u64, String> {
    let mut m3u8_text = match initial_text {
        Some(t) => t,
        None => {
            let raw_playlist = fetch_bytes(agent, url, MAX_PLAYLIST_BYTES)?;
            String::from_utf8_lossy(&raw_playlist).into_owned()
        }
    };
    let mut active_url = url.to_string();

    if m3u8_text.contains("#EXT-X-STREAM-INF:")
        && let Some(rel) = select_hls_variant(&m3u8_text)
    {
        let variant_url = join_url(url, &rel)?;
        let var_bytes = fetch_bytes(agent, &variant_url, MAX_PLAYLIST_BYTES)
            .map_err(|e| format!("Не удалось загрузить вариант HLS {variant_url}: {e}"))?;
        m3u8_text = String::from_utf8_lossy(&var_bytes).into_owned();
        active_url = variant_url;
    }

    let segments = parse_hls_segments(&active_url, &m3u8_text)?;
    if segments.is_empty() {
        return Err("HLS плейлист не содержит сегментов".to_string());
    }

    struct HlsStreamWriter {
        writer: BufWriter<File>,
        pending: BTreeMap<usize, Vec<u8>>,
        next_write: usize,
        total_bytes: u64,
        header: Vec<u8>,
        write_err: Option<String>,
    }

    impl HlsStreamWriter {
        fn push_and_flush(&mut self, idx: usize, bytes: Vec<u8>) -> Result<(), String> {
            if let Some(err) = &self.write_err {
                return Err(err.clone());
            }
            self.pending.insert(idx, bytes);
            while let Some(chunk) = self.pending.remove(&self.next_write) {
                if self.header.len() < 256 {
                    let need = 256 - self.header.len();
                    self.header.extend_from_slice(&chunk[..chunk.len().min(need)]);
                }
                if let Err(e) = self.writer.write_all(&chunk) {
                    let msg = format!("Ошибка записи сегмента: {e}");
                    self.write_err = Some(msg.clone());
                    return Err(msg);
                }
                self.total_bytes += chunk.len() as u64;
                self.next_write += 1;
            }
            Ok(())
        }
    }

    let file = File::create(tmp).map_err(|e| format!("Не удалось создать файл: {e}"))?;
    let stream_state = Mutex::new(HlsStreamWriter {
        writer: BufWriter::with_capacity(64 * 1024, file),
        pending: BTreeMap::new(),
        next_write: 0,
        total_bytes: 0,
        header: Vec::with_capacity(256),
        write_err: None,
    });

    let count = segments.len();
    let workers = count.clamp(1, 6);
    let next_idx = AtomicUsize::new(0);
    let aborted = AtomicBool::new(false);
    let total_downloaded = AtomicU64::new(0);

    std::thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| loop {
                if aborted.load(Ordering::Relaxed) {
                    return;
                }
                let idx = next_idx.fetch_add(1, Ordering::Relaxed);
                if idx >= count {
                    return;
                }
                let seg_url = &segments[idx];
                let mut fetched = None;
                for _ in 0..2 {
                    if aborted.load(Ordering::Relaxed) {
                        return;
                    }
                    if let Ok(bytes) = fetch_bytes(agent, seg_url, 32 * 1024 * 1024) {
                        fetched = Some(bytes);
                        break;
                    }
                }
                match fetched {
                    Some(bytes) => {
                        let new_total = total_downloaded.fetch_add(bytes.len() as u64, Ordering::Relaxed) + bytes.len() as u64;
                        if new_total > MAX_TOTAL_HLS_BYTES {
                            aborted.store(true, Ordering::Relaxed);
                            return;
                        }
                        if let Ok(mut guard) = stream_state.lock() {
                            if guard.push_and_flush(idx, bytes).is_err() {
                                aborted.store(true, Ordering::Relaxed);
                                return;
                            }
                        } else {
                            aborted.store(true, Ordering::Relaxed);
                            return;
                        }
                    }
                    None => {
                        aborted.store(true, Ordering::Relaxed);
                        return;
                    }
                }
            });
        }
    });

    let mut state = match stream_state.into_inner() {
        Ok(s) => s,
        Err(_) => {
            let _ = fs::remove_file(tmp);
            return Err("Ошибка потоковой записи HLS".to_string());
        }
    };

    if aborted.load(Ordering::Relaxed) {
        let err_msg = state
            .write_err
            .take()
            .unwrap_or_else(|| {
                if total_downloaded.load(Ordering::Relaxed) > MAX_TOTAL_HLS_BYTES {
                    "Превышен лимит размера HLS-потока".to_string()
                } else {
                    "Не удалось скачать все сегменты HLS".to_string()
                }
            });
        drop(state);
        let _ = fs::remove_file(tmp);
        return Err(err_msg);
    }

    if state.next_write != count {
        drop(state);
        let _ = fs::remove_file(tmp);
        return Err("Отсутствует сегмент HLS".to_string());
    }

    if let Err(e) = state.writer.flush() {
        drop(state);
        let _ = fs::remove_file(tmp);
        return Err(format!("Ошибка сброса буфера: {e}"));
    }

    let total_bytes = state.total_bytes;
    let header = state.header;
    drop(state.writer);

    if total_bytes < MIN_AUDIO_BYTES {
        let _ = fs::remove_file(tmp);
        return Err("Скачанный HLS-файл слишком мал".to_string());
    }
    if let Err(err) = validate_audio_header(&header) {
        let _ = fs::remove_file(tmp);
        return Err(err);
    }
    Ok(total_bytes)
}

pub fn download_audio_to_cache(
    url: &str,
    tmp_path: &str,
    proxy: Option<&str>,
) -> Result<u64, String> {
    let tmp = Path::new(tmp_path);
    if let Some(parent) = tmp.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Не удалось создать папку: {e}"))?;
    }

    let agent = build_agent(proxy)?;

    if url.contains(".m3u8") {
        return download_hls_to_cache(&agent, url, None, tmp);
    }

    // Direct progressive HTTP stream (sniff #EXTM3U for non-.m3u8 playlist URLs)
    let mut resp = agent
        .get(url)
        .call()
        .map_err(|e| format!("HTTP ошибка для {url}: {e}"))?;
    let mut reader = resp.body_mut().as_reader();
    let mut buf = [0u8; 64 * 1024];
    let first_n = reader
        .read(&mut buf)
        .map_err(|e| format!("Ошибка чтения потока: {e}"))?;
    if first_n == 0 {
        return Err("Скачанный файл слишком мал".to_string());
    }
    if buf[..first_n].starts_with(b"#EXTM3U") {
        let mut playlist = Vec::with_capacity(first_n);
        playlist.extend_from_slice(&buf[..first_n]);
        let rest_limit = MAX_PLAYLIST_BYTES.saturating_sub(first_n as u64);
        reader
            .take(rest_limit + 1)
            .read_to_end(&mut playlist)
            .map_err(|e| format!("Ошибка чтения плейлиста {url}: {e}"))?;
        if playlist.len() as u64 > MAX_PLAYLIST_BYTES {
            return Err(format!("Слишком большой ответ от {url}"));
        }
        let text = String::from_utf8_lossy(&playlist).into_owned();
        return download_hls_to_cache(&agent, url, Some(text), tmp);
    }

    let file = File::create(tmp).map_err(|e| format!("Не удалось создать файл: {e}"))?;
    let mut writer = BufWriter::with_capacity(64 * 1024, file);
    let mut header = Vec::with_capacity(256);
    header.extend_from_slice(&buf[..first_n.min(256)]);
    if let Err(e) = writer.write_all(&buf[..first_n]) {
        drop(writer);
        let _ = fs::remove_file(tmp);
        return Err(format!("Ошибка записи в кеш: {e}"));
    }
    let mut total_bytes: u64 = first_n as u64;

    loop {
        let n = match reader.read(&mut buf) {
            Ok(n) => n,
            Err(e) => {
                drop(writer);
                let _ = fs::remove_file(tmp);
                return Err(format!("Ошибка чтения потока: {e}"));
            }
        };
        if n == 0 {
            break;
        }
        if header.len() < 256 {
            let need = 256 - header.len();
            header.extend_from_slice(&buf[..n.min(need)]);
        }
        if let Err(e) = writer.write_all(&buf[..n]) {
            drop(writer);
            let _ = fs::remove_file(tmp);
            return Err(format!("Ошибка записи в кеш: {e}"));
        }
        total_bytes += n as u64;
    }
    if let Err(e) = writer.flush() {
        drop(writer);
        let _ = fs::remove_file(tmp);
        return Err(format!("Ошибка сброса буфера: {e}"));
    }

    if total_bytes < MIN_AUDIO_BYTES {
        let _ = fs::remove_file(tmp);
        return Err("Скачанный аудиофайл слишком мал".to_string());
    }
    if let Err(err) = validate_audio_header(&header) {
        let _ = fs::remove_file(tmp);
        return Err(err);
    }
    Ok(total_bytes)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;
    use std::net::TcpListener;
    use std::sync::Arc;

    fn spawn_http_server(routes: HashMap<String, Vec<u8>>) -> (String, std::thread::JoinHandle<()>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        let routes = Arc::new(routes);
        let expected = routes.len().max(1);
        let handle = std::thread::spawn(move || {
            for _ in 0..expected * 2 {
                let Ok((mut stream, _)) = listener.accept() else {
                    break;
                };
                let mut req_buf = [0u8; 2048];
                let n = stream.read(&mut req_buf).unwrap_or(0);
                let req_str = String::from_utf8_lossy(&req_buf[..n]);
                let path = req_str
                    .lines()
                    .next()
                    .and_then(|l| l.split_whitespace().nth(1))
                    .unwrap_or("/");
                if path == "/__stop" {
                    let _ = stream.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n");
                    break;
                }
                if let Some(body) = routes.get(path) {
                    let hdr = format!(
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        body.len()
                    );
                    let _ = stream.write_all(hdr.as_bytes());
                    let _ = stream.write_all(body);
                } else {
                    let _ = stream.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n");
                }
            }
        });
        (format!("http://{addr}"), handle)
    }

    #[test]
    fn direct_stream_downloads_valid_audio() {
        let mut payload = b"ID3".to_vec();
        payload.extend(vec![0xAB; 12_000]);
        let mut routes = HashMap::new();
        routes.insert("/track.mp3".to_string(), payload.clone());
        let (base, handle) = spawn_http_server(routes);

        let tmp = std::env::temp_dir().join("cat_rust_dl_direct.part");
        let _ = fs::remove_file(&tmp);
        let bytes = download_audio_to_cache(&format!("{base}/track.mp3"), tmp.to_str().unwrap(), None)
            .expect("direct download should succeed");
        let _ = ureq::get(&format!("{base}/__stop")).call();
        let _ = handle.join();

        assert_eq!(bytes, payload.len() as u64);
        assert_eq!(fs::read(&tmp).unwrap(), payload);
        let _ = fs::remove_file(&tmp);
    }

    #[test]
    fn hls_playlist_assembles_segments_in_order() {
        let init = b"ftypisom".to_vec();
        let seg1 = vec![1u8; 5000];
        let seg2 = vec![2u8; 5000];
        let mut expected = Vec::new();
        expected.extend_from_slice(&init);
        expected.extend_from_slice(&seg1);
        expected.extend_from_slice(&seg2);

        let playlist = b"#EXTM3U\n#EXT-X-MAP:URI=\"/init.mp4\"\n/seg1.m4s\n/seg2.m4s\n".to_vec();
        let mut routes = HashMap::new();
        routes.insert("/list.m3u8".to_string(), playlist);
        routes.insert("/init.mp4".to_string(), init);
        routes.insert("/seg1.m4s".to_string(), seg1);
        routes.insert("/seg2.m4s".to_string(), seg2);
        let (base, handle) = spawn_http_server(routes);

        let tmp = std::env::temp_dir().join("cat_rust_dl_hls.part");
        let _ = fs::remove_file(&tmp);
        let bytes = download_audio_to_cache(&format!("{base}/list.m3u8"), tmp.to_str().unwrap(), None)
            .expect("hls download should succeed");
        let _ = ureq::get(&format!("{base}/__stop")).call();
        let _ = handle.join();

        assert_eq!(bytes, expected.len() as u64);
        assert_eq!(fs::read(&tmp).unwrap(), expected);
        let _ = fs::remove_file(&tmp);
    }

    #[test]
    fn rejects_html_payload() {
        let mut html = b"<!DOCTYPE html><html>blocked".to_vec();
        html.extend(vec![b' '; 9000]);
        let mut routes = HashMap::new();
        routes.insert("/bad.mp3".to_string(), html);
        let (base, handle) = spawn_http_server(routes);

        let tmp = std::env::temp_dir().join("cat_rust_dl_bad.part");
        let _ = fs::remove_file(&tmp);
        let res = download_audio_to_cache(&format!("{base}/bad.mp3"), tmp.to_str().unwrap(), None);
        let _ = ureq::get(&format!("{base}/__stop")).call();
        let _ = handle.join();

        assert!(res.is_err());
        assert!(!tmp.exists());
    }

    #[test]
    fn rejects_invalid_proxy_and_undersized_payload() {
        let err = build_agent(Some("not-a-valid-proxy://bad host")).unwrap_err();
        assert!(err.contains("proxy"));

        let small = b"ID3short".to_vec();
        let mut routes = HashMap::new();
        routes.insert("/tiny.mp3".to_string(), small);
        let (base, handle) = spawn_http_server(routes);

        let tmp = std::env::temp_dir().join("cat_rust_dl_tiny.part");
        let _ = fs::remove_file(&tmp);
        let res = download_audio_to_cache(&format!("{base}/tiny.mp3"), tmp.to_str().unwrap(), None);
        let _ = ureq::get(&format!("{base}/__stop")).call();
        let _ = handle.join();

        assert!(res.is_err());
        assert!(!tmp.exists());
    }

    #[test]
    fn master_hls_playlist_resolves_relative_variant_and_segments() {
        let init = b"ftypisom".to_vec();
        let seg1 = vec![7u8; 9000];
        let mut expected = Vec::new();
        expected.extend_from_slice(&init);
        expected.extend_from_slice(&seg1);

        let master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=128000\nsub/media.m3u8\n".to_vec();
        let media = b"#EXTM3U\n#EXT-X-MAP:URI=\"init.mp4\"\nseg1.m4s\n".to_vec();
        let mut routes = HashMap::new();
        routes.insert("/v1/master.m3u8".to_string(), master);
        routes.insert("/v1/sub/media.m3u8".to_string(), media);
        routes.insert("/v1/sub/init.mp4".to_string(), init);
        routes.insert("/v1/sub/seg1.m4s".to_string(), seg1);
        let (base, handle) = spawn_http_server(routes);

        let tmp = std::env::temp_dir().join("cat_rust_dl_master.part");
        let _ = fs::remove_file(&tmp);
        let bytes = download_audio_to_cache(&format!("{base}/v1/master.m3u8"), tmp.to_str().unwrap(), Some("   "))
            .expect("master HLS download should succeed");
        let _ = ureq::get(&format!("{base}/__stop")).call();
        let _ = handle.join();

        assert_eq!(bytes, expected.len() as u64);
        assert_eq!(fs::read(&tmp).unwrap(), expected);
        let _ = fs::remove_file(&tmp);
    }
}
