import logging
from urllib.parse import urlparse

from PyQt6.QtCore import Qt, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import QFontDatabase, QFont, QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QFrame,
    QCheckBox, QTabWidget, QColorDialog, QStyledItemDelegate, QStyleOptionViewItem, QStyle,
)

from core.app_logging import token_fingerprint
from core.config import load_config, update_config
from core.memory_optimizer import is_windows_autostart_enabled
from core.theme_manager import (
    get_system_theme_colors, compute_theme_colors, normalize_accent_color, DEFAULT_ACCENT)
from core.version import APP_VERSION

logger = logging.getLogger(__name__)
from core.tasks import TaskRunner
from .styles import apply_application_theme, resolved_font_family
from .components import PageHeader, repolish, SmoothScrollArea, WheelSafeComboBox, WheelSafeSlider
from .equalizer_widget import EqualizerWidget


class FontComboBoxDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(200, 32)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        family = str(index.data(Qt.ItemDataRole.DisplayRole))
        painter.save()
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        if selected:
            painter.fillRect(opt.rect, opt.palette.highlight())
        painter.setPen(opt.palette.highlightedText().color() if selected else opt.palette.text().color())
        painter.setFont(QFont(resolved_font_family(family), 11))
        painter.drawText(opt.rect.adjusted(10, 0, -10, 0), Qt.AlignmentFlag.AlignVCenter, family)
        painter.restore()


class SettingsView(QWidget):
    auth_changed = pyqtSignal(bool, str)
    sc_auth_changed = pyqtSignal(bool, str)
    auth_requested = pyqtSignal()
    theme_refreshed = pyqtSignal()
    connection_changed = pyqtSignal(str)
    health_check_requested = pyqtSignal()
    behavior_changed = pyqtSignal()
    message_requested = pyqtSignal(str)
    remote_dialog_requested = pyqtSignal()
    remote_enabled_changed = pyqtSignal(bool)
    check_updates_requested = pyqtSignal()

    def __init__(self, ym_backend, fb_backend, parent=None, *, audio_player=None):
        super().__init__(parent)
        self.ym_backend, self.fb_backend = ym_backend, fb_backend
        self.cfg = load_config()
        self.runner = TaskRunner.get_instance()
        self._loading = True
        self._closed = False
        self._auth_generation = 0
        self._auth_task = None
        self._sc_auth_generation = 0
        self._sc_auth_task = None
        self._sc_login_dialog = None
        self._loaded_token = self.cfg.get("yandex_token", "")
        self._appearance_timer = QTimer(self)
        self._appearance_timer.setSingleShot(True)
        self._appearance_timer.timeout.connect(self._save_appearance)
        # Accent changes repolish the whole app stylesheet (~hundreds of ms).
        # Coalesce rapid changes and apply once the chooser settles.
        self._theme_apply_timer = QTimer(self)
        self._theme_apply_timer.setSingleShot(True)
        self._theme_apply_timer.setInterval(180)
        self._theme_apply_timer.timeout.connect(self._apply_pending_theme)
        self._pending_theme_force = False
        self._wallpaper_task = None
        self._wallpaper_force = False
        self._wallpaper_notify = False
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 12, 18, 16)
        root.setSpacing(12)
        root.addWidget(PageHeader("Настройки", "Оформление и поведение сохраняются сразу. Аккаунт и прокси — отдельными действиями."))
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName("Разделы настроек")
        root.addWidget(self.tabs, 1)
        self._scrolls = []
        appearance = self._add_tab("Оформление")
        playback = self._add_tab("Плеер")
        account_column = self._add_tab("Аккаунт")
        connection = self._add_tab("Подключение")
        self.scroll = self._scrolls[0]

        self.card_theme, theme = self._card("Акцентный цвет")
        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Источник"))
        self.combo_accent_source = WheelSafeComboBox()
        self.combo_accent_source.setAccessibleName("Источник акцентного цвета")
        self.combo_accent_source.addItem("Стоковый · #550000", "stock")
        self.combo_accent_source.addItem("Из обоев Windows", "wallpaper")
        self.combo_accent_source.addItem("Мой цвет", "manual")
        self.combo_accent_source.setCurrentIndex(max(0, self.combo_accent_source.findData(self.cfg.get("accent_source", "stock"))))
        self.combo_accent_source.currentIndexChanged.connect(self._on_accent_source_changed)
        mode_row.addWidget(self.combo_accent_source, 1)
        theme.addLayout(mode_row)
        color_row = QHBoxLayout()
        self.palette_swatch = QFrame()
        self.palette_swatch.setFixedSize(24, 24)
        color_row.addWidget(self.palette_swatch)
        self._manual_color = normalize_accent_color(self.cfg.get("accent_color")) or get_system_theme_colors()["accent_1"]
        self.input_accent = QLineEdit(self._manual_color)
        self.input_accent.setAccessibleName("Акцентный цвет HEX")
        self.input_accent.setPlaceholderText("#4dc76e")
        self.input_accent.setMaxLength(7)
        self.input_accent.setFixedWidth(110)
        self.input_accent.returnPressed.connect(self._apply_manual_accent)
        color_row.addWidget(self.input_accent)
        self.btn_pick_accent = QPushButton("Палитра…")
        self.btn_pick_accent.setAccessibleName("Выбрать акцентный цвет")
        self.btn_pick_accent.clicked.connect(self._choose_accent)
        color_row.addWidget(self.btn_pick_accent)
        self.btn_apply_accent = QPushButton("Применить цвет")
        self.btn_apply_accent.clicked.connect(self._apply_manual_accent)
        color_row.addWidget(self.btn_apply_accent)
        color_row.addStretch()
        theme.addLayout(color_row)
        self.palette_label = self._label("")
        theme.addWidget(self.palette_label)
        self.accent_status = self._label("Цвет меняет акценты интерфейса, но не исходные цвета рисунка кота.")
        theme.addWidget(self.accent_status)
        self.chk_follow_wallpaper = QCheckBox("Обновлять палитру при смене обоев")
        self.chk_follow_wallpaper.setChecked(self.cfg.get("follow_wallpaper", True))
        self.chk_follow_wallpaper.toggled.connect(self._schedule_appearance)
        theme.addWidget(self.chk_follow_wallpaper)
        theme_actions = QHBoxLayout()
        self.btn_sync_theme = QPushButton("Обновить из обоев")
        self.btn_sync_theme.clicked.connect(self._sync_theme)
        theme_actions.addWidget(self.btn_sync_theme)
        self.btn_wallpaper_accent = QPushButton("Вернуть цвета обоев")
        self.btn_wallpaper_accent.clicked.connect(self._use_wallpaper_accent)
        theme_actions.addWidget(self.btn_wallpaper_accent)
        theme_actions.addStretch()
        theme.addLayout(theme_actions)
        appearance.addWidget(self.card_theme)

        self.card_font, fonts = self._card("Шрифт")
        self.combo_font = WheelSafeComboBox()
        self.combo_font.setAccessibleName("Шрифт интерфейса")
        self.combo_font.setItemDelegate(FontComboBoxDelegate(self.combo_font))
        recommended = [self.cfg.get("font_family", "Calibri"), "Ndot 55", "Calibri", "Segoe UI", "Arial"]
        families = list(dict.fromkeys(recommended + sorted(f for f in QFontDatabase.families() if f != "Ndot")))
        self.combo_font.addItems(families)
        self.combo_font.setCurrentText(self.cfg.get("font_family", "Ndot 55"))
        self.combo_font.currentTextChanged.connect(self._schedule_appearance)
        fonts.addWidget(self.combo_font)
        self.chk_accent_only = QCheckBox("Только в заголовках и названиях треков")
        self.chk_accent_only.setChecked(self.cfg.get("font_accent_only", True))
        self.chk_accent_only.toggled.connect(self._schedule_appearance)
        fonts.addWidget(self.chk_accent_only)
        self.font_preview = QLabel("SeventeethCAT · Music for you\nРусский текст · Моя волна · Пресеты")
        self.font_preview.setWordWrap(True)
        self.font_preview.setTextFormat(Qt.TextFormat.PlainText)
        fonts.addWidget(self.font_preview)
        fonts.addWidget(self._label("Стоковый Ndot 55 оформляет английский текст. Русские буквы автоматически отображаются системным шрифтом."))
        appearance.addWidget(self.card_font)

        self.card_decorations, decorations = self._card("Фон и узоры")
        self.chk_background_doodles = QCheckBox("Фоновые узоры (котики, звёздочки, сердечки)")
        self.chk_background_doodles.setChecked(self.cfg.get("background_doodles", True))
        self.chk_background_doodles.toggled.connect(self._schedule_appearance)
        decorations.addWidget(self.chk_background_doodles)
        appearance.addWidget(self.card_decorations)
        appearance_actions = QHBoxLayout()
        self.btn_reset_appearance = QPushButton("Сбросить только оформление")
        self.btn_reset_appearance.clicked.connect(self._reset_appearance)
        appearance_actions.addWidget(self.btn_reset_appearance)
        appearance_actions.addStretch()
        appearance.addLayout(appearance_actions)
        appearance.addStretch()

        self.card_playback, player = self._card("Воспроизведение")
        self.chk_wave_autocontinue = QCheckBox("Продолжать мою волну автоматически")
        self.chk_wave_autocontinue.setChecked(self.cfg.get("wave_autocontinue", True))
        player.addWidget(self.chk_wave_autocontinue)
        player.addWidget(self._label("Пополнять очередь выбранным пресетом. Если выключить, плеер остановится в конце текущей очереди."))
        self.chk_preload = QCheckBox("Предзагружать следующие треки")
        self.chk_preload.setChecked(self.cfg.get("preload_enabled", True))
        player.addWidget(self.chk_preload)
        player.addWidget(self._label("Меньше пауз при переключении. Выключи, чтобы экономить трафик и место для аудиокеша."))
        self.chk_smtc = QCheckBox("Показывать трек в системном медиапанеле Windows")
        self.chk_smtc.setChecked(self.cfg.get("smtc_enabled", True))
        player.addWidget(self.chk_smtc)
        player.addWidget(self._label("Название, исполнитель и обложка в оверлее громкости и на экране блокировки; клавиши и кнопки наушников управляют плеером."))
        playback.addWidget(self.card_playback)
        self.card_equalizer = EqualizerWidget(audio_player, self)
        playback.addWidget(self.card_equalizer)
        self.card_behavior, behavior = self._card("Окно, память и запуск")
        self.chk_minimize_to_tray = QCheckBox("Сворачивать окно в трей")
        self.chk_minimize_to_tray.setChecked(self.cfg.get("minimize_to_tray", True))
        behavior.addWidget(self.chk_minimize_to_tray)
        self.chk_start_minimized = QCheckBox("Запускать свёрнутым в трей")
        self.chk_start_minimized.setChecked(self.cfg.get("start_minimized", False))
        behavior.addWidget(self.chk_start_minimized)
        self.chk_autostart_windows = QCheckBox("Автозапуск с Windows")
        autostart_default = bool(self.cfg.get("autostart_windows", False))
        try:
            if is_windows_autostart_enabled():
                autostart_default = True
        except Exception:
            pass
        self.chk_autostart_windows.setChecked(autostart_default)
        behavior.addWidget(self.chk_autostart_windows)
        self.chk_aggressive_bg_memory = QCheckBox("Агрессивная экономия ОЗУ в фоне")
        self.chk_aggressive_bg_memory.setChecked(self.cfg.get("aggressive_bg_memory", True))
        behavior.addWidget(self.chk_aggressive_bg_memory)
        self.chk_cat_animation = QCheckBox("Анимировать кота")
        self.chk_cat_animation.setChecked(self.cfg.get("cat_animation_enabled", True))
        behavior.addWidget(self.chk_cat_animation)
        behavior.addWidget(self._label("Кнопка закрытия завершает приложение. Пробел — пауза только в активном окне, ← / → — перемотка; сочетания не мешают вводу текста. Ползунки в настройках: сначала клик, затем колесико. Вне ползунка колесико прокручивает страницу."))
        playback.addWidget(self.card_behavior)
        playback.addStretch()
        for checkbox in (self.chk_wave_autocontinue, self.chk_preload, self.chk_smtc,
                         self.chk_minimize_to_tray, self.chk_start_minimized,
                         self.chk_autostart_windows, self.chk_aggressive_bg_memory,
                         self.chk_cat_animation):
            checkbox.toggled.connect(self._save_behavior)

        self.card_ym, account = self._card("Яндекс Музыка")
        self.account_status = self._label("Гостевой режим")
        self.account_status.setObjectName("AccentLabel")
        account.addWidget(self.account_status)
        account.addWidget(self._label("Вход открывает облачные лайки и персональную волну. Локальная медиатека работает и без аккаунта."))
        account_actions = QHBoxLayout()
        self.btn_qr_login = QPushButton("Войти по QR-коду")
        self.btn_qr_login.setProperty("class", "accent-btn")
        self.btn_qr_login.clicked.connect(self.auth_requested.emit)
        account_actions.addWidget(self.btn_qr_login)
        self.btn_logout = QPushButton("Выйти из аккаунта")
        self.btn_logout.clicked.connect(self._logout)
        account_actions.addWidget(self.btn_logout)
        account_actions.addStretch()
        account.addLayout(account_actions)
        account_column.addWidget(self.card_ym)
        self.card_token, manual = self._card("Вход с OAuth-токеном")
        manual.addWidget(self._label("Альтернатива QR-коду. Токен скрыт; новый аккаунт заменит текущий только после успешной проверки."))
        self.input_token = QLineEdit()
        self.input_token.setAccessibleName("OAuth-токен Яндекс Музыки")
        self.input_token.setPlaceholderText("OAuth-токен")
        self.input_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_token.setText(self._loaded_token)
        self.input_token.returnPressed.connect(self.save_settings)
        manual.addWidget(self.input_token)
        self.btn_token_login = QPushButton("Проверить токен и войти")
        self.btn_token_login.clicked.connect(self.save_settings)
        self.btn_save = self.btn_token_login  # Compatibility for existing callers.
        manual_actions = QHBoxLayout()
        manual_actions.addWidget(self.btn_token_login)
        manual_actions.addStretch()
        manual.addLayout(manual_actions)
        self.status_label = self._label("Токен сохранится только после успешного входа.")
        manual.addWidget(self.status_label)
        account_column.addWidget(self.card_token)

        self.card_sc, sc_account = self._card("Аккаунт SoundCloud")
        self.sc_account_status = self._label("Не авторизован (гостевой доступ)")
        self.sc_account_status.setObjectName("AccentLabel")
        sc_account.addWidget(self.sc_account_status)
        sc_desc = self._label("Вход открывает синхронизацию твоих лайков из SoundCloud.")
        sc_account.addWidget(sc_desc)
        sc_hint = self._label("Как получить токен: в браузере на soundcloud.com нажми F12 → Application (Хранилище) → Cookies → oauth_token")
        sc_hint.setToolTip("Как получить токен: в браузере на soundcloud.com нажми F12 -> Application (Хранилище) -> Cookies -> oauth_token")
        sc_account.addWidget(sc_hint)

        self.input_sc_token = QLineEdit()
        self.input_sc_token.setAccessibleName("OAuth-токен SoundCloud")
        self.input_sc_token.setPlaceholderText("OAuth-токен SoundCloud")
        self.input_sc_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_sc_token.setText(self.cfg.get("soundcloud_token", ""))
        self.input_sc_token.setToolTip("Как получить токен: в браузере на soundcloud.com нажми F12 -> Application (Хранилище) -> Cookies -> oauth_token")
        self.input_sc_token.returnPressed.connect(self.save_sc_token)
        sc_account.addWidget(self.input_sc_token)

        sc_actions = QHBoxLayout()
        self.btn_sc_browser_login = QPushButton("Войти через браузер")
        self.btn_sc_browser_login.setProperty("class", "accent-btn")
        self.btn_sc_browser_login.clicked.connect(self._open_sc_browser_login)
        sc_actions.addWidget(self.btn_sc_browser_login)
        self.btn_sc_login = QPushButton("Проверить токен / Войти")
        self.btn_sc_login.clicked.connect(self.save_sc_token)
        sc_actions.addWidget(self.btn_sc_login)
        self.btn_sc_logout = QPushButton("Выйти")
        self.btn_sc_logout.clicked.connect(self._logout_sc)
        sc_actions.addWidget(self.btn_sc_logout)
        sc_actions.addStretch()
        sc_account.addLayout(sc_actions)

        self.sc_status_label = self._label("Токен сохранится только после успешного входа.")
        sc_account.addWidget(self.sc_status_label)
        account_column.addWidget(self.card_sc)

        account_column.addStretch()

        self.card_health, health = self._card("Состояние сервисов")
        self.ym_health_lbl = self._label("Яндекс Музыка: ещё проверяем…")
        self.sc_health_lbl = self._label("SoundCloud: ещё проверяем…")
        for label in (self.ym_health_lbl, self.sc_health_lbl):
            label.setObjectName("ServiceStatus")
            health.addWidget(label)
        self.btn_check_connection = QPushButton("Проверить подключение")
        self.btn_check_connection.clicked.connect(self.health_check_requested.emit)
        health_actions = QHBoxLayout()
        health_actions.addWidget(self.btn_check_connection)
        health_actions.addStretch()
        health.addLayout(health_actions)
        connection.addWidget(self.card_health)

        self.card_vpn, proxy = self._card("Прокси для SoundCloud")
        proxy.addWidget(self._label("При работающем VPN/TUN оставь поле пустым. Иначе укажи HTTP/SOCKS-прокси, например локальный адрес Koala Clash."))
        self.input_proxy = QLineEdit()
        self.input_proxy.setAccessibleName("Прокси для SoundCloud")
        self.input_proxy.setPlaceholderText("Например, http://127.0.0.1:7890")
        self.input_proxy.setText(self.cfg.get("proxy", ""))
        self.input_proxy.returnPressed.connect(self.save_connection)
        proxy.addWidget(self.input_proxy)
        actions = QHBoxLayout()
        self.btn_save_proxy = QPushButton("Сохранить прокси")
        self.btn_save_proxy.setProperty("class", "accent-btn")
        self.btn_save_proxy.clicked.connect(self.save_connection)
        actions.addWidget(self.btn_save_proxy)
        actions.addStretch()
        proxy.addLayout(actions)
        self.connection_status = self._label("Прокси применяется к SoundCloud, загрузке обложек и текстов. Настройки аккаунта не изменяются.")
        proxy.addWidget(self.connection_status)
        connection.addWidget(self.card_vpn)

        self.card_remote, remote_layout = self._card("Удалённое управление с телефона")
        self.chk_remote_enabled = QCheckBox("Включить веб-пульт для телефона в локальной сети (Wi-Fi)")
        self.chk_remote_enabled.setChecked(bool(self.cfg.get("remote_enabled", False)))
        self.chk_remote_enabled.toggled.connect(self._on_remote_enabled_toggled)
        remote_layout.addWidget(self.chk_remote_enabled)
        self.remote_status_label = self._label("Пульт выключен")
        remote_layout.addWidget(self.remote_status_label)
        remote_actions = QHBoxLayout()
        self.btn_open_remote = QPushButton("Показать QR-код и PIN")
        self.btn_open_remote.clicked.connect(self.remote_dialog_requested.emit)
        remote_actions.addWidget(self.btn_open_remote)
        remote_actions.addStretch()
        remote_layout.addLayout(remote_actions)
        connection.addWidget(self.card_remote)

        self.card_updates, updates_layout = self._card("Обновления и версия")
        self.version_label = QLabel(f"Текущая версия: {APP_VERSION}")
        self.version_label.setObjectName("AccentLabel")
        updates_layout.addWidget(self.version_label)
        self.chk_auto_check_updates = QCheckBox("Автоматически проверять обновления при запуске")
        self.chk_auto_check_updates.setChecked(bool(self.cfg.get("auto_check_updates", True)))
        self.chk_auto_check_updates.toggled.connect(self._on_auto_check_updates_toggled)
        updates_layout.addWidget(self.chk_auto_check_updates)
        updates_actions = QHBoxLayout()
        self.btn_check_updates = QPushButton("Проверить обновления")
        self.btn_check_updates.clicked.connect(self.check_updates_requested.emit)
        updates_actions.addWidget(self.btn_check_updates)
        updates_actions.addStretch()
        updates_layout.addLayout(updates_actions)
        self.update_status_label = self._label("Обновления ещё не проверялись.")
        updates_layout.addWidget(self.update_status_label)
        connection.addWidget(self.card_updates)

        connection.addStretch()
        self._loading = False
        self._set_accent_controls()
        self._update_font_preview()
        self.update_palette_display()
        self.update_auth_status(bool(ym_backend and getattr(ym_backend, "is_authorized", False)), ym_backend.account_login() if (ym_backend and hasattr(ym_backend, "account_login")) else "")
        sc_auth = bool(fb_backend and getattr(fb_backend, "is_authorized", False))
        sc_login = fb_backend.account_login() if (fb_backend and hasattr(fb_backend, "account_login")) else ""
        self.update_sc_auth_status(sc_auth, sc_login)

    def _add_tab(self, name):
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 12, 4, 8)
        column.setSpacing(12)
        scroll.setWidget(content)
        self.tabs.addTab(scroll, name)
        self._scrolls.append(scroll)
        return column

    @staticmethod
    def _label(text):
        label = QLabel(text)
        label.setObjectName("MutedLabel")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    @staticmethod
    def _card(title):
        card = QFrame()
        card.setObjectName("SettingsCard")
        column = QVBoxLayout(card)
        column.setContentsMargins(16, 14, 16, 14)
        column.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        column.addWidget(heading)
        return card, column

    def _schedule_appearance(self, *args):
        if not self._loading and not self._closed:
            self._update_font_preview()
            self._appearance_timer.start(120)

    def _update_font_preview(self):
        family = str(resolved_font_family(self.combo_font.currentText())).replace("'", "").replace('"', "")
        self.font_preview.setStyleSheet(f"font-family: '{family}', 'Segoe UI'; font-size: 18px; padding: 5px 0;")

    def _save_appearance(self):
        if self._closed or self._loading:
            return
        update_config(font_family=self.combo_font.currentText(), font_accent_only=self.chk_accent_only.isChecked(),
                      background_doodles=self.chk_background_doodles.isChecked(),
                      follow_wallpaper=self.chk_follow_wallpaper.isChecked())
        self._apply_pending_theme()

    def _save_behavior(self, *args):
        if self._loading or self._closed:
            return
        update_config(
            wave_autocontinue=self.chk_wave_autocontinue.isChecked(),
            preload_enabled=self.chk_preload.isChecked(),
            smtc_enabled=self.chk_smtc.isChecked(),
            minimize_to_tray=self.chk_minimize_to_tray.isChecked(),
            start_minimized=self.chk_start_minimized.isChecked(),
            autostart_windows=self.chk_autostart_windows.isChecked(),
            aggressive_bg_memory=self.chk_aggressive_bg_memory.isChecked(),
            cat_animation_enabled=self.chk_cat_animation.isChecked(),
        )
        self.behavior_changed.emit()

    def _on_remote_enabled_toggled(self, checked: bool):
        if self._loading or self._closed:
            return
        self.remote_enabled_changed.emit(bool(checked))

    def _on_auto_check_updates_toggled(self, checked: bool):
        if self._loading or self._closed:
            return
        update_config(auto_check_updates=bool(checked))

    def update_remote_status(self, enabled: bool, url: str = "", clients: int = 0):
        self.chk_remote_enabled.blockSignals(True)
        self.chk_remote_enabled.setChecked(bool(enabled))
        self.chk_remote_enabled.blockSignals(False)
        if enabled and url:
            self.remote_status_label.setText(f"Работает: {url} · подключено устройств: {clients}")
        elif enabled:
            self.remote_status_label.setText(f"Работает · подключено устройств: {clients}")
        else:
            self.remote_status_label.setText("Пульт выключен")

    def update_version_status(self, text: str):
        self.update_status_label.setText(str(text or ""))

    def _set_accent_controls(self):
        source = self.combo_accent_source.currentData()
        manual = source == "manual"
        wallpaper = source == "wallpaper"
        for widget in (self.input_accent, self.btn_pick_accent, self.btn_apply_accent):
            widget.setEnabled(manual)
        self.chk_follow_wallpaper.setEnabled(wallpaper)
        self.btn_sync_theme.setVisible(wallpaper)
        self.btn_wallpaper_accent.setVisible(not wallpaper)

    def _on_accent_source_changed(self, *args):
        self._set_accent_controls()
        if self._loading or self._closed:
            return
        source = self.combo_accent_source.currentData()
        update_config(accent_source=source, accent_color=self._manual_color)
        self.palette_label.setText("Применяем оформление…")
        self._queue_theme_apply()

    def _apply_manual_accent(self):
        if self._closed:
            return
        color = normalize_accent_color(self.input_accent.text())
        if not color:
            self.accent_status.setText("Укажи цвет в формате #RRGGBB, например #4dc76e. Предыдущий цвет не изменён.")
            self.input_accent.setProperty("state", "error")
            repolish(self.input_accent)
            return
        self._manual_color = color
        self.input_accent.setText(color)
        self.input_accent.setProperty("state", "")
        repolish(self.input_accent)
        self.combo_accent_source.blockSignals(True)
        self.combo_accent_source.setCurrentIndex(self.combo_accent_source.findData("manual"))
        self.combo_accent_source.blockSignals(False)
        self._set_accent_controls()
        update_config(accent_source="manual", accent_color=color)
        self.accent_status.setText("Цвет сохранён. Оранжевые глаза и красные полоски кота не зависят от акцента.")
        # Instant feedback: the swatch and label must not wait for the full
        # stylesheet repolish that follows on the debounce timer.
        self.palette_swatch.setStyleSheet(
            f"background: {color}; border: 1px solid #2e3731; border-radius: 6px;")
        self.palette_label.setText(f"Сейчас: твой цвет · {color}")
        self._queue_theme_apply()

    def _choose_accent(self):
        selected = QColorDialog.getColor(QColor(normalize_accent_color(self.input_accent.text()) or self._manual_color),
                                        self, "Акцент приложения", QColorDialog.ColorDialogOption.DontUseNativeDialog)
        if selected.isValid():
            self.input_accent.setText(selected.name())
            self._apply_manual_accent()

    def _use_wallpaper_accent(self):
        self.combo_accent_source.setCurrentIndex(self.combo_accent_source.findData("wallpaper"))
        self._sync_theme()

    def _reset_appearance(self):
        self._appearance_timer.stop()
        self._loading = True
        self.combo_font.setCurrentText("Ndot 55")
        self.chk_accent_only.setChecked(True)
        self.chk_background_doodles.setChecked(True)
        self.chk_follow_wallpaper.setChecked(True)
        self._manual_color = DEFAULT_ACCENT
        self.input_accent.setText(DEFAULT_ACCENT)
        self.combo_accent_source.setCurrentIndex(self.combo_accent_source.findData("stock"))
        self._loading = False
        self._update_font_preview()
        update_config(accent_source="stock", accent_color=DEFAULT_ACCENT)
        self._save_appearance()
        self.message_requested.emit("Оформление сброшено. Аккаунт, громкость и медиатека не изменены.")

    def _apply_current_theme(self, colors=None):
        apply_application_theme(colors, target=self.window())
        self.update_palette_display(colors)
        self.theme_refreshed.emit()

    def _queue_theme_apply(self, force=False):
        self._pending_theme_force = self._pending_theme_force or force
        self._theme_apply_timer.start()

    def _apply_pending_theme(self):
        if self._closed:
            return
        force, self._pending_theme_force = self._pending_theme_force, False
        if load_config().get("accent_source") == "wallpaper":
            # Wallpaper palette extraction is PIL work; keep it off the GUI
            # thread even when the palette is only a cache lookup.
            self._request_wallpaper_theme(force)
        else:
            self._apply_current_theme(get_system_theme_colors(force=force))

    def _request_wallpaper_theme(self, force=False):
        self._wallpaper_force = self._wallpaper_force or force
        if self._wallpaper_task is not None:
            return
        self._start_wallpaper_task()

    def _start_wallpaper_task(self):
        force, self._wallpaper_force = self._wallpaper_force, False

        def compute():
            return compute_theme_colors(force=force)

        self._wallpaper_task = self.runner.submit(
            compute, self._on_wallpaper_colors, self._on_wallpaper_error,
            lane="palette")

    def _on_wallpaper_colors(self, colors):
        self._wallpaper_task = None
        if self._closed:
            return
        if load_config().get("accent_source") != "wallpaper":
            # The user switched to a manual/stock colour while the palette was
            # being computed; that newer choice must win.
            self._wallpaper_force = False
            self._wallpaper_notify = False
            return
        self._apply_current_theme(colors)
        if self._wallpaper_notify:
            self._wallpaper_notify = False
            self.message_requested.emit(
                f"Цвета пересчитаны по обоям. Акцент: {colors['accent_1']}")
        if self._wallpaper_force:
            self._start_wallpaper_task()

    def _on_wallpaper_error(self, error):
        self._wallpaper_task = None
        self._wallpaper_force = False
        self._wallpaper_notify = False
        if not self._closed:
            self.message_requested.emit(f"Не удалось пересчитать цвета по обоям: {error}")

    def update_palette_display(self, colors=None):
        colors = colors or get_system_theme_colors()
        source = {"stock": "стоковый цвет", "wallpaper": "текущие обои Windows",
                  "manual": "твой цвет", "windows": "акцент Windows"}.get(
                      colors.get("palette_source"), "стоковый цвет")
        self.palette_label.setText(f"Сейчас: {source} · {colors['accent_1']}")
        self.palette_swatch.setStyleSheet(f"background: {colors['accent_1']}; border: 1px solid {colors['border']}; border-radius: 6px;")

    def _sync_theme(self):
        self._wallpaper_notify = True
        self._wallpaper_force = True
        self._save_appearance()
        self.message_requested.emit("Пересчитываем цвета по обоям…")

    def update_health_display(self, report):
        for source, name, label in (("yandex", "Яндекс Музыка", self.ym_health_lbl),
                                    ("soundcloud", "SoundCloud", self.sc_health_lbl)):
            service = report.get(source, {})
            label.setText(f"{name}: {service.get('msg', 'Ещё проверяем…')}")
            label.setProperty("state", "ok" if service.get("ok") else "error")
            repolish(label)

    def update_auth_status(self, is_auth, username=""):
        self.account_status.setText(f"Выполнен вход: {username or 'аккаунт Яндекс'}" if is_auth else "Гостевой режим · локальные лайки и плейлисты доступны")
        self.btn_qr_login.setText("Другой аккаунт по QR" if is_auth else "Войти по QR-коду")
        self.btn_logout.setVisible(bool(self.ym_backend and self.ym_backend.token))
        current = load_config().get("yandex_token", "")
        if self.input_token.text() == self._loaded_token:
            self.input_token.setText(current)
        self._loaded_token = current

    def _logout(self):
        self._auth_generation += 1
        if self._auth_task is not None:
            self.runner.cancel(self._auth_task)
            self._auth_task = None
        update_config(yandex_token="")
        if self.ym_backend:
            self.ym_backend.apply_client("", self.ym_backend.prepare_client(""))
        self.input_token.setText("")
        self._loaded_token = ""
        self.input_token.setEnabled(True)
        self.btn_save.setEnabled(True)
        self.update_auth_status(False)
        self.auth_changed.emit(False, "")
        self.message_requested.emit("Выход выполнен. Локальные лайки и плейлисты остались.")

    def save_connection(self):
        if self._closed:
            return
        proxy = self.input_proxy.text().strip()
        parsed = urlparse(proxy)
        if proxy and (parsed.scheme not in {"http", "https", "socks5", "socks5h"} or not parsed.hostname):
            self.connection_status.setText("Укажи полный адрес прокси, например http://127.0.0.1:7890, или оставь поле пустым.")
            self.input_proxy.setFocus()
            return
        update_config(proxy=proxy)
        if self.fb_backend:
            self.fb_backend.set_proxy(proxy)
        from core.cover_loader import CoverLoader
        from core.lyrics_backend import LyricsBackend
        CoverLoader.get_instance().set_proxy(proxy)
        LyricsBackend.get_instance().set_proxy(proxy)
        self.connection_changed.emit(proxy)
        self.connection_status.setText("Прокси сохранён. Настройки аккаунта не изменены.")
        self.message_requested.emit("Подключение сохранено.")

    def save_settings(self):
        """Explicit token login; it never silently saves or clears a proxy."""
        if self._closed or self._auth_task is not None:
            return
        token = self.input_token.text().strip()
        if not token:
            self.status_label.setText("Введи токен для входа. Для выхода используй «Выйти из аккаунта».")
            self.input_token.setFocus()
            return
        if self.ym_backend and (token != self.ym_backend.token or (token and not self.ym_backend.is_authorized)):
            self._auth_generation += 1
            generation = self._auth_generation
            self.btn_save.setEnabled(False)
            self.input_token.setEnabled(False)
            self.status_label.setText("Проверяем аккаунт в фоне… Плеер продолжает работать.")
            self._auth_task = self.runner.submit(
                lambda: self.ym_backend.prepare_client(token),
                lambda result, g=generation, t=token: self._on_client_prepared(g, t, result),
                lambda error, g=generation: self._on_auth_error(g))
        else:
            self.status_label.setText("Этот аккаунт уже подключён.")

    def _on_client_prepared(self, generation, token, result):
        if generation != self._auth_generation or self._closed:
            return
        self._auth_task = None
        self.btn_save.setEnabled(True)
        self.input_token.setEnabled(True)
        if not result[1]:
            self.status_label.setText(f"{result[2]} Предыдущий токен не изменён.")
            return
        update_config(yandex_token=token)
        self.ym_backend.apply_client(token, result)
        self._loaded_token = token
        username = self.ym_backend.account_login()
        self.update_auth_status(True, username)
        self.auth_changed.emit(True, username)
        self.status_label.setText("Аккаунт проверен и сохранён.")
        self.message_requested.emit("Вход выполнен. Аккаунт сохранён.")

    def _on_auth_error(self, generation):
        if generation == self._auth_generation and not self._closed:
            self._auth_task = None
            self.btn_save.setEnabled(True)
            self.input_token.setEnabled(True)
            self.status_label.setText("Не удалось проверить аккаунт. Предыдущий токен не изменён.")

    def update_sc_auth_status(self, authorized: bool, username: str = ""):
        self.btn_sc_logout.setEnabled(authorized)
        if authorized:
            name = username or (self.fb_backend.account_login() if self.fb_backend else "") or "Пользователь"
            self.sc_account_status.setText(f"Авторизован: {name}")
            self.sc_status_label.setText("Аккаунт активен.")
        else:
            self.sc_account_status.setText("Не авторизован (гостевой доступ)")
            self.sc_status_label.setText("Токен сохранится только после успешного входа.")

    def _open_sc_browser_login(self):
        if self._closed:
            return
        from .soundcloud_login_dialog import SoundCloudLoginDialog
        parent_window = self.window() if hasattr(self, "window") else self
        dialog = SoundCloudLoginDialog(parent_window)
        self._sc_login_dialog = dialog
        dialog.datadome_received.connect(self._on_sc_datadome_received)
        dialog.token_received.connect(
            lambda token, d=dialog: self.save_sc_token(token, dialog=d)
        )
        try:
            dialog.exec()
        finally:
            if self._sc_login_dialog is dialog:
                self._sc_login_dialog = None
            dialog.deleteLater()

    def _on_sc_datadome_received(self, value: str):
        """Store the DataDome session cookie captured together with the token."""
        value = (value or "").strip()
        if not value:
            return
        update_config(soundcloud_datadome=value)
        if self.fb_backend is not None and hasattr(self.fb_backend, "set_datadome"):
            self.fb_backend.set_datadome(value)
        logger.info("SoundCloud: DataDome-cookie сохранён для записи лайков")

    def _enable_sc_controls(self):
        self.btn_sc_login.setEnabled(True)
        if hasattr(self, "btn_sc_browser_login"):
            self.btn_sc_browser_login.setEnabled(True)
        self.input_sc_token.setEnabled(True)

    @staticmethod
    def _notify_dialog(dialog, success, message="", username=""):
        if dialog is None:
            return
        try:
            dialog.set_verification_result(success, message, username)
        except RuntimeError:
            # The dialog was closed while the request was in flight.
            pass

    def save_sc_token(self, token=None, dialog=None):
        if self._closed:
            return
        if token is not None and isinstance(token, str):
            self.input_sc_token.setText(token)
        raw = self.input_sc_token.text().strip()
        token = raw.strip("\"'").strip()
        if token.lower().startswith("oauth "):
            token = token[6:].strip()
        if not token:
            message = "Введи токен для входа. Для выхода используй «Выйти»."
            self.sc_status_label.setText(message)
            self.input_sc_token.setFocus()
            self._notify_dialog(dialog, False, message)
            return
        if not self.fb_backend:
            message = "Бэкенд SoundCloud недоступен."
            self.sc_status_label.setText(message)
            self._notify_dialog(dialog, False, message)
            return
        # A browser token must never be dropped because an older manual check
        # is still running: supersede that request instead.
        if self._sc_auth_task is not None:
            self._sc_auth_generation += 1
            self.runner.cancel(self._sc_auth_task)
            self._sc_auth_task = None
        self._sc_auth_generation += 1
        generation = self._sc_auth_generation
        self.btn_sc_login.setEnabled(False)
        if hasattr(self, "btn_sc_browser_login"):
            self.btn_sc_browser_login.setEnabled(False)
        self.input_sc_token.setEnabled(False)
        self.sc_status_label.setText("Проверяем токен SoundCloud…")
        logger.info("SoundCloud: проверка токена (sha256 %s)",
                    token_fingerprint(token))

        def check_token(t):
            verify = getattr(self.fb_backend, "verify_token", None)
            if callable(verify):
                return verify(t)
            # Compatibility path for test doubles / older backends.
            old = self.fb_backend.soundcloud_token
            self.fb_backend.set_token(t)
            try:
                profile = self.fb_backend.get_user_profile()
            except Exception:
                self.fb_backend.set_token(old)
                raise
            if not profile:
                self.fb_backend.set_token(old)
                return {"ok": False, "profile": None, "status": None,
                        "reason": "SoundCloud не подтвердил токен."}
            return {"ok": True, "profile": profile, "status": 200, "reason": ""}

        self._sc_auth_task = self.runner.submit(
            lambda: check_token(token),
            lambda result, g=generation, t=token, d=dialog: self._on_sc_token_verified(g, t, result, d),
            lambda error, g=generation, d=dialog: self._on_sc_auth_error(g, d, error),
        )

    def _on_sc_token_verified(self, generation, token, result, dialog=None):
        if generation != self._sc_auth_generation or self._closed:
            return
        self._sc_auth_task = None
        self._enable_sc_controls()
        if isinstance(result, dict) and "ok" in result:
            ok = bool(result.get("ok"))
            profile = result.get("profile") or {}
            reason = (result.get("reason") or "").strip()
        else:
            profile = result or {}
            ok = bool(profile)
            reason = "" if ok else "SoundCloud не подтвердил токен."
        if not ok:
            message = reason or "SoundCloud не подтвердил токен."
            self.sc_status_label.setText(f"Не удалось войти в SoundCloud: {message}")
            logger.warning("SoundCloud: вход отклонён: %s", message)
            self._notify_dialog(dialog, False, message)
            return
        update_config(soundcloud_token=token)
        self.fb_backend.set_token(token)
        username = profile.get("username") or "SoundCloud User"
        if hasattr(self.fb_backend, "sc_username"):
            self.fb_backend.sc_username = username
        if hasattr(self.fb_backend, "sc_user_id"):
            self.fb_backend.sc_user_id = profile.get("id")
        self.update_sc_auth_status(True, username)
        self.sc_status_label.setText("Вход выполнен успешно.")
        logger.info("SoundCloud: вход выполнен, пользователь %s", username)
        self.sc_auth_changed.emit(True, username)
        self.message_requested.emit(f"SoundCloud: авторизован как {username}.")
        self._notify_dialog(dialog, True, "", username)

    def _on_sc_auth_error(self, generation, dialog=None, error=None):
        if generation != self._sc_auth_generation or self._closed:
            return
        self._sc_auth_task = None
        self._enable_sc_controls()
        detail = f"{type(error).__name__}: {error}" if error else "неизвестная ошибка"
        message = f"Ошибка при проверке токена SoundCloud ({detail})."
        self.sc_status_label.setText(message)
        logger.warning("SoundCloud: %s", message)
        self._notify_dialog(dialog, False, message)

    def _logout_sc(self):
        if self._sc_auth_task is not None:
            self.runner.cancel(self._sc_auth_task)
            self._sc_auth_task = None
        update_config(soundcloud_token="", soundcloud_datadome="")
        if self.fb_backend:
            self.fb_backend.set_token("")
            if hasattr(self.fb_backend, "set_datadome"):
                self.fb_backend.set_datadome("")
        self.input_sc_token.setText("")
        self.input_sc_token.setEnabled(True)
        self.btn_sc_login.setEnabled(True)
        if hasattr(self, "btn_sc_browser_login"):
            self.btn_sc_browser_login.setEnabled(True)
        self.update_sc_auth_status(False)
        self.sc_auth_changed.emit(False, "")
        self.message_requested.emit("Выход из SoundCloud выполнен.")

    def cancel_auth_verification(self):
        self._auth_generation += 1
        if self._auth_task is not None:
            self.runner.cancel(self._auth_task)
        self._auth_task = None
        self._sc_auth_generation += 1
        if self._sc_auth_task is not None:
            self.runner.cancel(self._sc_auth_task)
        self._sc_auth_task = None
        self.input_token.setEnabled(True)
        self.btn_save.setEnabled(True)
        self._enable_sc_controls()

    def shutdown(self):
        if self._closed:
            return
        self._theme_apply_timer.stop()
        if self._wallpaper_task is not None:
            self.runner.cancel(self._wallpaper_task)
            self._wallpaper_task = None
        if self._appearance_timer.isActive():
            self._appearance_timer.stop()
            self._save_appearance()
        # Saving appearance may have scheduled a palette lookup; drop it.
        if self._wallpaper_task is not None:
            self.runner.cancel(self._wallpaper_task)
            self._wallpaper_task = None
        self.card_equalizer.shutdown()
        self._closed = True
        if self._sc_login_dialog is not None:
            self._sc_login_dialog.reject()
            self._sc_login_dialog = None
        self.cancel_auth_verification()
