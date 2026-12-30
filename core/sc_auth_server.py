"""Local HTTP loopback server for seamless browser-based SoundCloud authentication.



Accepts OAuth tokens sent from the user's browser (via bookmarklet or DevTools snippet)

without requiring manual cookie inspection or file decryption.

"""



import html

import http.server

import json

import logging

import re

import secrets

import threading

import urllib.parse

from typing import Callable, Optional

from .app_logging import token_fingerprint



logger = logging.getLogger(__name__)



DEFAULT_AUTH_PORT = 37281



SUCCESS_HTML = """<!DOCTYPE html>

<html lang="ru">

<head>

  <meta charset="utf-8">

  <title>SeventeenthCAT - Авторизация успешна</title>

  <meta name="viewport" content="width=device-width, initial-scale=1">

  <style>

    body {

      background: #111113;

      color: #eeeeee;

      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;

      display: flex;

      align-items: center;

      justify-content: center;

      min-height: 100vh;

      margin: 0;

    }

    .card {

      background: #18181b;

      border: 1px solid #27272a;

      border-radius: 16px;

      padding: 36px 44px;

      text-align: center;

      max-width: 460px;

      box-shadow: 0 16px 36px rgba(0,0,0,0.6);

    }

    .icon {

      font-size: 48px;

      margin-bottom: 12px;

    }

    h1 {

      color: #22c55e;

      margin: 0 0 12px 0;

      font-size: 24px;

      font-weight: 700;

    }

    p {

      color: #a1a1aa;

      line-height: 1.5;

      font-size: 15px;

      margin: 8px 0;

    }

    .hint {

      margin-top: 20px;

      font-size: 13px;

      color: #71717a;

    }

  </style>

</head>

<body>

  <div class="card">

    <div class="icon">🐾</div>

    <h1>Вход выполнен!</h1>

    <p>OAuth-токен SoundCloud успешно передан в SeventeenthCAT.</p>

    <p>Плеер уже подключился к твоему профилю.</p>

    <div class="hint">Эту вкладку можно закрыть.</div>

  </div>

</body>

</html>"""



ERROR_HTML = """<!DOCTYPE html>

<html lang="ru">

<head>

  <meta charset="utf-8">

  <title>SeventeenthCAT - Ошибка авторизации</title>

  <style>

    body {

      background: #111113;

      color: #eeeeee;

      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;

      display: flex;

      align-items: center;

      justify-content: center;

      min-height: 100vh;

      margin: 0;

    }

    .card {

      background: #18181b;

      border: 1px solid #ef4444;

      border-radius: 16px;

      padding: 32px 40px;

      text-align: center;

      max-width: 440px;

    }

    h1 { color: #ef4444; margin: 0 0 12px 0; font-size: 22px; }

    p { color: #a1a1aa; font-size: 14px; }

  </style>

</head>

<body>

  <div class="card">

    <h1>Ошибка авторизации</h1>

    <p>__ERROR_MESSAGE__</p>

    <p style="font-size: 12px; color: #71717a;">Попробуйте заново из окна настроек SeventeenthCAT.</p>

  </div>

</body>

</html>"""



HELPER_HTML = """<!DOCTYPE html>

<html lang="ru">

<head>

  <meta charset="utf-8">

  <title>SeventeenthCAT - Помощник авторизации SoundCloud</title>

  <meta name="viewport" content="width=device-width, initial-scale=1">

  <style>

    body {

      background: #0e0e11;

      color: #e4e4e7;

      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;

      display: flex;

      align-items: center;

      justify-content: center;

      min-height: 100vh;

      margin: 0;

      padding: 20px;

      box-sizing: border-box;

    }

    .card {

      background: #18181b;

      border: 1px solid #27272a;

      border-radius: 16px;

      padding: 36px 40px;

      text-align: center;

      max-width: 520px;

      box-shadow: 0 16px 40px rgba(0,0,0,0.6);

    }

    .icon { font-size: 42px; margin-bottom: 8px; }

    h2 { margin: 0 0 16px 0; font-size: 22px; color: #fafafa; }

    p { color: #a1a1aa; font-size: 14px; line-height: 1.6; margin: 12px 0; text-align: left; }

    .step-num {

      display: inline-block;

      width: 22px;

      height: 22px;

      line-height: 22px;

      text-align: center;

      border-radius: 50%;

      background: #3f3f46;

      color: #fafafa;

      font-size: 12px;

      font-weight: bold;

      margin-right: 8px;

    }

    .action-box {

      background: #27272a;

      border: 2px dashed #52525b;

      border-radius: 12px;

      padding: 16px;

      margin: 20px 0;

      text-align: center;

    }

    .bookmarklet-btn {

      display: inline-block;

      padding: 12px 24px;

      background: #ea580c;

      color: #ffffff;

      font-size: 15px;

      font-weight: bold;

      text-decoration: none;

      border-radius: 10px;

      box-shadow: 0 4px 14px rgba(234, 88, 12, 0.4);

      cursor: grab;

      user-select: none;

    }

    .bookmarklet-btn:active { cursor: grabbing; }

    .hint { font-size: 12px; color: #71717a; margin-top: 8px; }

    .link { color: #f97316; text-decoration: underline; }

  </style>

</head>

<body>

  <div class="card">

    <div class="icon">🐾</div>

    <h2>Вход в SoundCloud для SeventeenthCAT</h2>

    <p><span class="step-num">1</span>Открой <a class="link" href="https://soundcloud.com" target="_blank">soundcloud.com</a> и убедись, что ты вошёл в аккаунт.</p>

    <p><span class="step-num">2</span>Перетащи кнопку ниже на панель закладок браузера (Ctrl+Shift+B). Закладка привязана к текущему окну входа — после перезапуска плеера её нужно создать заново:</p>

    <div class="action-box">

      <a href="__BOOKMARKLET_URL__" class="bookmarklet-btn">🔗 Вход в SeventeenthCAT</a>

      <div class="hint">Удерживай кнопку мыши и перетащи её на панель закладок вверху браузера. Если браузер запрещает перетаскивание javascript-ссылок, вернись в плеер и нажми «Скопировать закладку в буфер».</div>

    </div>

    <p><span class="step-num">3</span>Перейди на вкладку SoundCloud и нажми на созданную закладку. Плеер покажет «Проверяем аккаунт…», а затем результат входа.</p>

    <p><strong>Если браузер блокирует передачу:</strong> открой DevTools (F12) → Application → Cookies → <code>soundcloud.com</code>, скопируй значение cookie <code>oauth_token</code> и вставь его в поле «Войти по токену» в окне плеера. Это тот же токен, ничего дополнительно искать не нужно.</p>

  </div>

</body>

</html>"""





class _AuthHTTPRequestHandler(http.server.BaseHTTPRequestHandler):

    """Internal HTTP handler for loopback authentication requests."""



    def log_message(self, format, *args):

        # Silence standard HTTP access logging to keep terminal clean,

        # and strip query strings so callback tokens/nonces/dd never reach logs.

        try:

            msg = format % args

        except Exception:

            msg = f"{format} {args}"

        msg = re.sub(r"\?[^\s\"']*", "?[REDACTED]", msg)

        logger.debug("SoundCloudAuthServer HTTP: %s", msg)



    def _send_no_cache_headers(self):

        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")



    def _send_cors_headers(self):

        self.send_header("Access-Control-Allow-Origin", "https://soundcloud.com")

        self.send_header("Access-Control-Allow-Private-Network", "true")

        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")

        self.send_header("Access-Control-Allow-Headers", "*")

        self._send_no_cache_headers()



    def do_OPTIONS(self):

        parsed = urllib.parse.urlparse(self.path)

        self.send_response(204)

        if parsed.path == "/auth/callback":

            self._send_cors_headers()

        else:

            self._send_no_cache_headers()

        self.end_headers()



    def do_GET(self):

        parsed = urllib.parse.urlparse(self.path)

        qs = urllib.parse.parse_qs(parsed.query)



        server_obj: SoundCloudAuthServer = self.server.auth_server_ref  # type: ignore



        if parsed.path in ("/auth", "/auth/help"):

            self.send_response(200)

            self._send_no_cache_headers()

            self.send_header("Content-Type", "text/html; charset=utf-8")

            self.end_headers()

            bookmarklet = server_obj.get_bookmarklet_code()

            page = HELPER_HTML.replace("__BOOKMARKLET_URL__", html.escape(bookmarklet, quote=True))

            logger.info("SoundCloudAuthServer: выдана helper-страница (порт %d)", server_obj.bound_port)

            self.wfile.write(page.encode("utf-8"))

            return



        if parsed.path == "/auth/status":

            self.send_response(200)

            self._send_no_cache_headers()

            self.send_header("Content-Type", "application/json; charset=utf-8")

            self.end_headers()

            self.wfile.write(
                ('{"running": true, "token_received": %s}'
                 % ("true" if server_obj.token_received.is_set() else "false")).encode("utf-8")
            )

            return



        if parsed.path == "/auth/callback":

            nonce = qs.get("nonce", [""])[0]

            token = qs.get("token", [""])[0]

            datadome = qs.get("dd", [""])[0]



            if server_obj.nonce and nonce != server_obj.nonce:

                self.send_response(403)

                self._send_cors_headers()

                self.send_header("Content-Type", "text/html; charset=utf-8")

                self.end_headers()

                err_body = ERROR_HTML.replace("__ERROR_MESSAGE__", "Неверный код безопасности (nonce).")

                self.wfile.write(err_body.encode("utf-8"))

                server_obj._notify_error(
                    "Закладка устарела (nonce не совпадает). Открой страницу входа в плеере заново и повтори."
                )

                return



            if not token:

                self.send_response(400)

                self._send_cors_headers()

                self.send_header("Content-Type", "text/html; charset=utf-8")

                self.end_headers()

                err_body = ERROR_HTML.replace("__ERROR_MESSAGE__", "Токен не был передан в запросе.")

                self.wfile.write(err_body.encode("utf-8"))

                server_obj._notify_error(
                    "Браузер не нашёл cookie oauth_token. Войди на soundcloud.com или вставь токен вручную."
                )

                return



            # Clean and unquote token thoroughly

            token = urllib.parse.unquote(token).strip("\"' ").strip()

            if token.lower().startswith("oauth "):

                token = token[6:].strip()

            token = token.strip("\"' ").strip()



            server_obj._handle_token_received(token, datadome)



            self.send_response(200)

            self._send_cors_headers()

            self.send_header("Content-Type", "text/html; charset=utf-8")

            self.end_headers()

            self.wfile.write(SUCCESS_HTML.encode("utf-8"))

            return



        # Any other path: 404

        self.send_response(404)

        self._send_no_cache_headers()

        self.send_header("Content-Type", "text/plain; charset=utf-8")

        self.end_headers()

        self.wfile.write(b"Not Found")





class SoundCloudAuthServer:

    """Manages an ephemeral loopback HTTP server to receive SoundCloud OAuth tokens."""



    def __init__(self, port: int = DEFAULT_AUTH_PORT,
                 on_token: Optional[Callable[[str], None]] = None,
                 on_error: Optional[Callable[[str], None]] = None,
                 on_datadome: Optional[Callable[[str], None]] = None):

        self.requested_port = port

        self.bound_port = 0

        self.nonce = secrets.token_hex(16)

        self.on_token = on_token

        self.on_error = on_error

        self.on_datadome = on_datadome

        self._token_lock = threading.Lock()

        self._seen_fingerprints = set()

        self.received_token: Optional[str] = None

        self.received_datadome: str = ""

        self.token_received = threading.Event()

        self._httpd: Optional[http.server.HTTPServer] = None

        self._thread: Optional[threading.Thread] = None

        self._lock = threading.Lock()

        self._is_running = False

        self._generation = 0



    @property

    def is_running(self) -> bool:

        with self._lock:

            return self._is_running



    def start(self) -> int:

        """Start the loopback HTTP server in a background thread. Returns the bound port."""

        with self._lock:

            if self._is_running:

                return self.bound_port



            # Try requested port first, then fall back to dynamic port (0)

            ports_to_try = [self.requested_port, 0] if self.requested_port > 0 else [0]

            last_err = None

            for p in ports_to_try:

                try:

                    self._httpd = http.server.HTTPServer(("127.0.0.1", p), _AuthHTTPRequestHandler)

                    self._httpd.auth_server_ref = self  # type: ignore

                    self.bound_port = self._httpd.server_address[1]

                    break

                except OSError as e:

                    last_err = e

                    continue



            if not self._httpd:

                raise RuntimeError(f"Не удалось запустить локальный сервер авторизации: {last_err}")



            self._generation += 1

            gen = self._generation

            httpd = self._httpd

            self._is_running = True

            self.token_received.clear()

            self.received_token = None

            self.received_datadome = ""

            self._seen_fingerprints.clear()



            self._thread = threading.Thread(
                target=self._run_server,
                args=(gen, httpd),
                daemon=True,
                name="SoundCloudAuthServerThread",
            )

            self._thread.start()

            logger.info("SoundCloudAuthServer запущен на 127.0.0.1:%d", self.bound_port)

            return self.bound_port



    def _run_server(self, gen: int, httpd: http.server.HTTPServer):

        try:

            if httpd:

                httpd.serve_forever(poll_interval=0.2)

        except Exception:

            logger.exception("Ошибка в цикле SoundCloudAuthServer")

        finally:

            with self._lock:

                if self._generation == gen:

                    self._is_running = False



    def _notify_error(self, message: str):

        """Report a browser-side failure to the dialog without raising."""

        logger.warning("SoundCloudAuthServer: %s", message)

        if self.on_error:

            try:

                self.on_error(message)

            except Exception:

                logger.exception("Исключение в callback on_error")



    def _handle_token_received(self, token: str, datadome: str = "") -> bool:

        token = (token or "").strip()

        if not token:

            return False

        datadome = urllib.parse.unquote(datadome or "").strip().strip("\"' ").strip()

        if datadome.lower().startswith("datadome="):

            datadome = datadome.split("=", 1)[1].strip()

        datadome = datadome.split(";", 1)[0].strip()

        fingerprint = token_fingerprint(token)

        with self._token_lock:

            if fingerprint in self._seen_fingerprints:

                # The browser may retry (double click, page reload). Ignore the
                # duplicate so the dialog sees one verification, not two.

                logger.info("SoundCloudAuthServer: повторный токен пропущен (sha256 %s)", fingerprint)

                return False

            self._seen_fingerprints.add(fingerprint)

        self.received_token = token

        self.token_received.set()

        if datadome:

            self.received_datadome = datadome

            logger.info("SoundCloudAuthServer получил DataDome-cookie (длина %d)", len(datadome))

            if self.on_datadome:

                try:

                    self.on_datadome(datadome)

                except Exception:

                    logger.exception("Исключение в callback on_datadome")

        logger.info("SoundCloudAuthServer получил токен (длина %d, sha256 %s)", len(token), fingerprint)

        if self.on_token:

            try:

                self.on_token(token)

            except Exception:

                logger.exception("Исключение в callback on_token")

        return True



    def stop(self):

        """Stop and terminate the HTTP server cleanly."""

        with self._lock:

            if not self._is_running or not self._httpd:

                return

            self._generation += 1

            self._is_running = False

            httpd = self._httpd

            thread = self._thread

            self._httpd = None

            self._thread = None



        def _shutdown():

            try:

                httpd.shutdown()

                httpd.server_close()

            except Exception:

                pass



        threading.Thread(target=_shutdown, daemon=True).start()

        if thread and thread.is_alive() and threading.current_thread() != thread:

            # Never block the GUI for a full second while closing a dialog.
            thread.join(timeout=0.2)

        logger.info("SoundCloudAuthServer остановлен")



    def get_bookmarklet_code(self) -> str:

        """Returns the bookmarklet javascript: URL."""

        port = self.bound_port or self.requested_port

        missing = (
            "SeventeenthCAT: cookie oauth_token недоступна (возможно, HttpOnly). "
            "Открой DevTools - Application - Cookies - soundcloud.com, скопируй "
            "oauth_token и вставь его в поле «Войти по токену» в окне плеера."
        )

        rejected = (
            "SeventeenthCAT: сервер отклонил передачу (HTTP "
        )

        offline = (
            "SeventeenthCAT: ошибка связи с плеером. Убедись, что окно входа открыто, и повтори. "
        )

        js = (

            f"(function(){{"

            f"var m=document.cookie.match(/(?:^|;\\s*)oauth_token=([^;]+)/);"

            f"if(!m){{alert('{missing}');return;}}"

            f"var token=m[1];"

            f"var d=document.cookie.match(/(?:^|;\\s*)datadome=([^;]+)/);"

            f"var dd=d?encodeURIComponent(d[1]):'';"

            f"var url='http://127.0.0.1:{port}/auth/callback?token='+encodeURIComponent(token)+'&dd='+dd+'&nonce={self.nonce}';"

            f"fetch(url,{{mode:'cors',cache:'no-store'}}).then(function(r){{"

            f"if(r.ok){{alert('✓ Токен SoundCloud передан. Плеер проверяет аккаунт.');}}"

            f"else{{alert('{rejected}'+r.status+'). Открой окно входа в плеере заново и повтори.');}}"

            f"}}).catch(function(e){{alert('{offline}'+e);}});"

            f"}})();"

        )

        return "javascript:" + js



    def get_console_snippet(self) -> str:

        """Returns JavaScript code formatted for execution in browser DevTools Console."""

        port = self.bound_port or self.requested_port

        return (

            f"(() => {{\n"

            f"  const m = document.cookie.match(/(?:^|;\\s*)oauth_token=([^;]+)/);\n"

            f"  if (!m) return console.error('SeventeenthCAT: cookie oauth_token не найдена. Скопируй её из DevTools -> Application -> Cookies и вставь в плеер вручную.');\n"

            f"  const token = m[1];\n"

            f"  const d = document.cookie.match(/(?:^|;\\s*)datadome=([^;]+)/);\n"

            f"  const dd = d ? encodeURIComponent(d[1]) : '';\n"

            f"  const url = 'http://127.0.0.1:{port}/auth/callback?token=' + encodeURIComponent(token) + '&dd=' + dd + '&nonce={self.nonce}';\n"

            f"  fetch(url, {{ mode: 'cors', cache: 'no-store' }})\n"

            f"    .then(r => r.ok\n"

            f"      ? console.log('%c✓ SeventeenthCAT: токен передан, плеер проверяет аккаунт', 'color:#22c55e;font-size:14px;font-weight:bold;')\n"

            f"      : console.error('SeventeenthCAT: сервер отклонил токен, HTTP ' + r.status + '. Открой окно входа заново.'))\n"

            f"    .catch(err => console.error('SeventeenthCAT: ошибка связи с плеером. Убедись, что окно входа открыто.', err));\n"

            f"}})();"

        )


