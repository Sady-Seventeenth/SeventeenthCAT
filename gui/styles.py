"""One wallpaper-aware theme for every page, popup and dialog.

Button dimensions intentionally belong to widgets/layouts. Global fixed heights
were overriding the title bar, hearts and transport buttons in the old UI.
"""

from core.theme_manager import get_system_theme_colors


def resolved_font_family(family):
    """The stock file is Ndot / style 55; do not rename or patch the font."""
    from PyQt6.QtGui import QFontDatabase
    if str(family).casefold().replace("-", "").replace(" ", "") == "ndot55":
        families = QFontDatabase.families()
        return "Ndot 55" if "Ndot 55" in families else "Ndot" if "Ndot" in families else family
    return family


def build_theme_qss(colors=None, font_family="Segoe UI", font_accent_only=True):
    colors = colors or get_system_theme_colors()
    accent = colors.get("accent_1", "#550000")
    accent_fg = colors.get("accent_fg", accent)
    secondary = colors.get("accent_2", accent)
    hover = colors.get("accent_1_hover", secondary)
    rgb = colors.get("accent_rgb", "85, 0, 0")
    accent_text = colors.get("accent_text", "#ffffff")
    panel = colors.get("bg_panel", "#151a17")
    card = colors.get("bg_card", "#1b201c")
    dark = colors.get("bg_dark", "#101512")
    border = colors.get("border", "#2e3731")
    muted = colors.get("muted", "#9aaba4")
    # Quote the chosen family; font choices also work in the all-interface mode.
    chosen = str(resolved_font_family(font_family)).replace("'", "").replace('"', "")
    base_font = "'Segoe UI'" if font_accent_only else f"'{chosen}', 'Segoe UI'"
    accent_font = f"'{chosen}', 'Segoe UI'"
    sidebar = panel
    return f"""
QWidget {{
    background: transparent; color: #f1f2ef; font-family: {base_font};
    font-size: 13px; outline: none;
}}
QMainWindow, #MainContainer {{ background: transparent; }}
QLabel {{ border: none; }}
#TitleBar {{ background: transparent; border-bottom: 1px solid {border}; }}
#TitleLabel {{ font-family: {accent_font}; font-size: 14px; font-weight: 700; }}
#Sidebar {{ background: {sidebar}; border-right: 1px solid {border}; }}
#Divider {{ background: {border}; border: none; margin: 5px 2px; }}
#PlayerBar {{ background: transparent; }}
#PageHeader {{
    background: {panel}; border: 1px solid {border}; border-radius: 12px;
}}
#PageTitle {{ font-family: {accent_font}; font-size: 22px; font-weight: 700; }}
#HeroTitle {{ font-family: {accent_font}; font-size: 29px; font-weight: 700; }}
#SectionTitle {{ font-family: {accent_font}; font-size: 15px; font-weight: 700; }}
#AuthCodeLabel {{ font-family: 'Consolas', 'Segoe UI', monospace; font-size: 23px; font-weight: 700; letter-spacing: 4px; color: #f1f2ef; }}
#MutedLabel, #TrackArtist {{ color: {muted}; }}
#TrackTitle {{ font-family: {accent_font}; font-size: 13px; font-weight: 700; }}
#PlayerTimer {{ color: {muted}; font-size: 11px; }}
#BalanceLabel {{ color: {muted}; font-size: 12px; }}
#ReleaseNotes {{ background: {card}; border: 1px solid {border}; border-radius: 8px; padding: 8px; color: #f1f2ef; }}
QPushButton#SecondaryButton {{ background: {card}; color: #f1f2ef; border: 1px solid {border}; border-radius: 8px; padding: 6px 12px; font-weight: 600; }}
QPushButton#SecondaryButton:hover {{ background: rgba({rgb}, 25); border-color: rgba({rgb}, 90); }}
#PlayerProgressTime {{ color: {muted}; font-size: 10px; padding: 0; margin: 0; }}
#AccentLabel {{ color: {accent_fg}; font-weight: 600; }}
#ErrorLabel {{ color: #f08a94; }}
#ServiceStatus[state="ok"] {{ color: {secondary}; }}
#ServiceStatus[state="error"] {{ color: #f08a94; }}
#QrCard {{ background: #ffffff; border: none; border-radius: 12px; }}
#QrLabel {{ color: #252b28; background: #ffffff; }}
#LyricText {{ color: #f1f2ef; font-size: 17px; padding: 12px 16px; }}
#SettingsCard, #PlaylistDetail, #EmptyState {{
    background: {panel}; border: 1px solid {border}; border-radius: 12px;
}}
QPushButton {{
    background: {card}; border: 1px solid {border}; border-radius: 8px;
    padding: 8px 12px; font-weight: 600;
}}
QPushButton:hover {{ background: rgba({rgb}, 30); border-color: rgba({rgb}, 100); }}
QPushButton:pressed {{ background: rgba({rgb}, 50); }}
QPushButton:focus {{ border-color: {accent}; }}
QPushButton:disabled {{ color: #59645e; border-color: {border}; }}
QPushButton#IconButton, #ControlBtn, #HeartBtn, #TrackHeartBtn, #QuickPlayBtn {{
    background: transparent; border: 1px solid transparent; border-radius: 8px;
    padding: 0; margin: 0;
}}
QPushButton#IconButton:hover, #ControlBtn:hover, #HeartBtn:hover, #TrackHeartBtn:hover, #QuickPlayBtn:hover {{
    background: rgba(255, 255, 255, 15); border-color: transparent;
}}
QPushButton#IconButton:checked, #ControlBtn:checked, #HeartBtn:checked, #TrackHeartBtn:checked {{
    background: rgba({rgb}, 28); border-color: rgba({rgb}, 85);
}}
QPushButton#IconButton:focus {{ border-color: {accent}; }}
#TitleButton, #CloseButton {{ background: transparent; padding: 0; margin: 0; border: none; border-radius: 0; }}
#TitleButton:hover {{ background: rgba(255, 255, 255, 18); }}
#CloseButton:hover {{ background: #b43e43; }}
#TitleButton:pressed {{ background: rgba({rgb}, 45); }}
#CloseButton:pressed {{ background: #912f35; }}
#TitleButton:focus, #CloseButton:focus {{ border-bottom: 1px solid {accent}; }}
#NavButton {{
    background: transparent; border: 1px solid transparent; padding: 8px 12px;
    text-align: left; color: {muted}; font-size: 12px; border-radius: 8px;
}}
#NavButton:hover {{ background: rgba(255, 255, 255, 10); color: #f1f2ef; }}
#NavButton:checked {{ background: rgba({rgb}, 23); border-color: rgba({rgb}, 48); color: #f1f2ef; }}
#NavButton[playlist="true"] {{ padding: 0; }}
#NavButtonLabel {{ font-size: 12px; color: {muted}; }}
#NavButton:checked #NavButtonLabel {{ color: #f1f2ef; }}
#EqualizerValue {{ color: {accent_fg}; font-size: 11px; }}
#EqualizerFrequency {{ color: {muted}; font-size: 10px; }}
#SearchBtn, #BrowserAuthBtn, QPushButton[class="accent-btn"] {{
    background: {accent}; color: {accent_text}; border: 1px solid transparent;
    border-radius: 8px; padding: 8px 16px; font-weight: 700;
}}
#SearchBtn:hover, #BrowserAuthBtn:hover, QPushButton[class="accent-btn"]:hover {{ background: {hover}; }}
#PillPlayButton {{ background: #efefe9; color: #131713; border: none; border-radius: 16px; padding: 8px 12px; }}
#PillPlayButton:hover {{ background: {secondary}; }}
#PlayButton {{ background: transparent; border: 2px solid #e5e8df; border-radius: 22px; padding: 0; }}
#PlayButton:hover {{ background: rgba({rgb}, 25); border-color: {secondary}; }}
#TextButton {{ background: transparent; color: {accent_fg}; border: none; padding: 4px 8px; }}
#TextButton:hover {{ background: rgba({rgb}, 15); }}
#RecentQueryButton {{ background: transparent; border: none; padding: 0; border-radius: 8px; }}
#RecentQueryButton:hover {{ background: rgba({rgb}, 20); }}
#CollectionCard {{ background: transparent; border: none; border-radius: 12px; padding: 0; }}
#CollectionCard:hover, #CollectionCard:focus {{ background: rgba(255,255,255,8); border: none; }}
#TrackRow {{ background: transparent; border: 1px solid transparent; border-radius: 8px; }}
#TrackRow:hover {{ background: rgba(255,255,255,8); border-color: rgba({rgb}, 48); }}
QLineEdit {{ background: {card}; border: 1px solid {border}; border-radius: 8px; padding: 8px 12px; selection-background-color: {accent}; selection-color: {accent_text}; }}
QLineEdit:focus {{ border-color: {accent}; }}
QLineEdit[state="error"] {{ border-color: #f08a94; }}
QLineEdit#OvalSearchInput {{ border-radius: 17px; padding: 0 12px; }}
QComboBox {{ background: {card}; border: 1px solid {border}; border-radius: 8px; padding: 7px 12px; }}
QComboBox:focus {{ border-color: {accent}; }}
QComboBox::drop-down {{ border: none; width: 23px; }}
QComboBox#HeroPresetCombo {{ padding: 6px 2px 6px 8px; }}
QComboBox#HeroPresetCombo::drop-down {{ width: 16px; }}
QComboBox QAbstractItemView {{ background: {panel}; border: 1px solid {border}; selection-background-color: {accent}; selection-color: {accent_text}; padding: 4px; }}
QCheckBox {{ spacing: 9px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {border}; border-radius: 4px; background: {card}; }}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; }}
QCheckBox::indicator:hover {{ border-color: {accent}; }}
QScrollArea, QStackedWidget, QTabWidget::pane {{ background: transparent; border: none; }}
QListWidget#TrackList, QListWidget#StatsList, QListWidget#QueueList {{
    background: transparent; border: none; padding: 0;
}}
QListWidget#TrackList::item, QListWidget#StatsList::item, QListWidget#QueueList::item {{
    background: transparent; border: 1px solid transparent; border-radius: 9px;
    margin: 2px 0; padding: 0;
}}
QListWidget#TrackList::item:hover, QListWidget#StatsList::item:hover, QListWidget#QueueList::item:hover {{ background: rgba(255,255,255,9); }}
QListWidget#TrackList::item:selected, QListWidget#StatsList::item:selected, QListWidget#QueueList::item:selected {{ background: rgba({rgb}, 18); border-color: rgba({rgb}, 50); }}
QTabBar::tab {{
    background: transparent; color: {muted}; border: 1px solid transparent;
    border-bottom: 2px solid transparent; padding: 9px 15px; margin-right: 4px;
    font-weight: 600;
}}
QTabBar::tab:selected {{ color: #f1f2ef; border-bottom-color: {accent}; }}
QTabBar::tab:hover {{ color: {secondary}; background: rgba(255,255,255,5); }}
QSlider {{ background: transparent; border: none; padding: 0; }}
QSlider::groove:horizontal {{ height: 3px; background: {border}; border-radius: 1px; }}
QSlider::sub-page:horizontal {{ height: 3px; background: {accent}; border-radius: 1px; }}
QSlider::add-page:horizontal {{ height: 3px; background: {border}; border-radius: 1px; }}
QSlider::handle:horizontal {{ background: #ebeee7; width: 10px; margin: -3px 0; border-radius: 5px; }}
QSlider::handle:horizontal:hover {{ background: {secondary}; }}
QSlider:disabled::sub-page:horizontal {{ background: #535e56; }}
QSlider::groove:vertical {{ width: 3px; background: transparent; }}
QSlider::handle:vertical {{ height: 10px; margin: 0 -3px; background: transparent; border-radius: 5px; }}
QScrollBar:vertical {{ border: none; background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: rgba({rgb}, 110); border-radius: 3px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {hover}; }}
QScrollBar:horizontal {{ border: none; background: transparent; height: 8px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: rgba({rgb}, 110); border-radius: 3px; min-width: 32px; }}
QScrollBar::handle:horizontal:hover {{ background: {hover}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMenu {{ background: {panel}; border: 1px solid {border}; border-radius: 8px; padding: 6px; }}
QMenu::item {{ padding: 8px 20px; border-radius: 5px; }}
QMenu::item:selected {{ background: rgba({rgb}, 30); }}
QMenu::item:disabled {{ color: #67766c; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 5px 8px; }}
#TrayMenu {{ background: {panel}; border: 1px solid {border}; border-radius: 8px; padding: 4px; font-size: 12px; }}
#TrayMenu::item {{ padding: 5px 10px; border-radius: 5px; }}
#TrayMenu::separator {{ height: 1px; background: {border}; margin: 4px 6px; }}
QToolTip, QLabel#VolumePopup {{ background: {card}; color: #f1f2ef; border: 1px solid {border}; padding: 5px 8px; border-radius: 5px; }}
QDialog, QMessageBox, QInputDialog {{ background: {dark}; }}
#SearchOverlayPopup, #QueuePanel, #LyricsCard, #WavePresetsCard {{ background: {panel}; border: 1px solid {border}; border-radius: 12px; }}
#SourceBadge {{ color: {muted}; background: rgba(255,255,255,8); border-radius: 4px; padding: 2px 5px; font-size: 9px; }}
#LyricLine {{ color: #819087; font-size: 19px; font-weight: 600; border-left: 3px solid transparent; border-radius: 8px; padding: 12px 16px; }}
#LyricLine:hover {{ color: #f1f2ef; background: rgba(255,255,255,7); }}
#LyricLine[active="true"] {{ color: {secondary}; background: rgba({rgb}, 19); border-left-color: {accent}; }}
#Toast {{ background: {card}; border: 1px solid {border}; border-radius: 8px; padding: 10px 16px; }}
ClickableArtistLabel:hover {{ color: {secondary}; text-decoration: underline; }}
#ArtistHeroCard {{
    background: {panel}; border: 1px solid {border}; border-radius: 12px;
}}
#AlbumCard {{
    background: {panel}; border: 1px solid {border}; border-radius: 12px;
}}
#AlbumCard:hover, #AlbumCard:focus {{
    background: rgba(255, 255, 255, 8); border-color: rgba({rgb}, 90);
}}
QPushButton#AlbumQuickPlayBtn {{
    background: {accent}; color: {accent_text}; border: none; border-radius: 16px;
    padding: 0; margin: 0;
}}
QPushButton#AlbumQuickPlayBtn:hover {{ background: {hover}; }}
QPushButton#ArtistPrimaryBtn {{
    background: {accent}; color: {accent_text}; border: 1px solid transparent;
    border-radius: 10px; padding: 8px 18px; font-weight: 700;
}}
QPushButton#ArtistPrimaryBtn:hover {{ background: {hover}; }}
QPushButton#ArtistPrimaryBtn:disabled {{ background: {card}; color: #59645e; border-color: {border}; }}
QPushButton#ArtistSecondaryBtn {{
    background: {card}; color: #f1f2ef; border: 1px solid {border};
    border-radius: 10px; padding: 8px 16px; font-weight: 600;
}}
QPushButton#ArtistSecondaryBtn:hover {{
    background: rgba({rgb}, 28); border-color: rgba({rgb}, 100);
}}
QPushButton#ArtistSecondaryBtn:disabled {{ color: #59645e; border-color: {border}; }}
"""


_last_font_signature = None
_last_qss = None


def apply_application_theme(colors=None, target=None):
    """Apply saved appearance without touching credentials, volume or presets.

    ``target`` limits the expensive stylesheet repolish to one top-level window
    (its children and parented dialogs inherit it). Repolishing the whole
    QApplication costs ~5x more and is only needed once at startup.
    """
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QApplication
    from core.config import load_config

    global _last_font_signature, _last_qss
    app = QApplication.instance()
    config = load_config()
    colors = colors or get_system_theme_colors()
    family = resolved_font_family(config.get("font_family", "Segoe UI"))
    accent_only = config.get("font_accent_only", True)
    qss = build_theme_qss(colors, family, accent_only)
    if app:
        font_signature = (family, bool(accent_only))
        if font_signature != _last_font_signature:
            font = QFont(family if not accent_only else "Segoe UI", 10)
            font.setFamilies([family, "Segoe UI", "sans-serif"] if not accent_only else ["Segoe UI", "sans-serif"])
            app.setFont(font)
            _last_font_signature = font_signature
        if target is not None:
            if target.styleSheet() != qss:
                target.setStyleSheet(qss)
        # A full app stylesheet repolish costs hundreds of milliseconds; never
        # repeat it for an identical result (e.g. the two calls made by
        # "recalculate from wallpaper").
        elif qss != _last_qss:
            app.setStyleSheet(qss)
            _last_qss = qss
    return colors
