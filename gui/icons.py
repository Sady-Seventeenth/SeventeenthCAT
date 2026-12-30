import functools
import math
from pathlib import Path
from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import QIcon, QPixmap, QPainter, QPainterPath, QColor, QPen, QBrush

def render_play_icon(color="#FFFFFF", size=24) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    margin = size * 0.22
    path = QPainterPath()
    # Play triangle pointing right
    path.moveTo(margin + 1, margin)
    path.lineTo(size - margin + 1, size / 2.0)
    path.lineTo(margin + 1, size - margin)
    path.closeSubpath()

    painter.fillPath(path, QBrush(QColor(color)))
    painter.end()
    return QIcon(pix)

def render_pause_icon(color="#FFFFFF", size=24) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    bar_w = size * 0.18
    bar_h = size * 0.55
    y = (size - bar_h) / 2.0
    spacing = size * 0.16
    x1 = (size - (2 * bar_w + spacing)) / 2.0
    x2 = x1 + bar_w + spacing

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))
    painter.drawRoundedRect(QRectF(x1, y, bar_w, bar_h), bar_w * 0.4, bar_w * 0.4)
    painter.drawRoundedRect(QRectF(x2, y, bar_w, bar_h), bar_w * 0.4, bar_w * 0.4)
    painter.end()
    return QIcon(pix)

def render_next_icon(color="#CBD5E1", size=22) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    margin = size * 0.24
    h = size - 2 * margin
    mid_y = size / 2.0

    # Triangle
    path = QPainterPath()
    path.moveTo(margin, margin)
    path.lineTo(size - margin - 3, mid_y)
    path.lineTo(margin, size - margin)
    path.closeSubpath()
    painter.fillPath(path, QBrush(QColor(color)))

    # Vertical bar
    bar_w = 2.5
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))
    painter.drawRoundedRect(QRectF(size - margin - 1.5, margin, bar_w, h), 1.2, 1.2)
    painter.end()
    return QIcon(pix)

def render_prev_icon(color="#CBD5E1", size=22) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    margin = size * 0.24
    h = size - 2 * margin
    mid_y = size / 2.0

    # Vertical bar
    bar_w = 2.5
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))
    painter.drawRoundedRect(QRectF(margin - 1, margin, bar_w, h), 1.2, 1.2)

    # Triangle pointing left
    path = QPainterPath()
    path.moveTo(size - margin, margin)
    path.lineTo(margin + 2.5, mid_y)
    path.lineTo(size - margin, size - margin)
    path.closeSubpath()
    painter.fillPath(path, QBrush(QColor(color)))

    painter.end()
    return QIcon(pix)

def render_shuffle_icon(active=False, color="#94A3B8", active_color="#FF0080", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(active_color if active else color)
    pen = QPen(c, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    m = size * 0.2
    # Arrow 1: top-left to bottom-right
    p1 = QPainterPath()
    p1.moveTo(m, m + 2)
    p1.cubicTo(size * 0.45, m + 2, size * 0.55, size - m - 2, size - m - 2, size - m - 2)
    painter.drawPath(p1)

    # Arrowhead 1
    a1 = QPainterPath()
    a1.moveTo(size - m - 5, size - m - 4)
    a1.lineTo(size - m - 1, size - m - 2)
    a1.lineTo(size - m - 5, size - m)
    painter.drawPath(a1)

    # Arrow 2: bottom-left to top-right
    p2 = QPainterPath()
    p2.moveTo(m, size - m - 2)
    p2.cubicTo(size * 0.45, size - m - 2, size * 0.55, m + 2, size - m - 2, m + 2)
    painter.drawPath(p2)

    # Arrowhead 2
    a2 = QPainterPath()
    a2.moveTo(size - m - 5, m)
    a2.lineTo(size - m - 1, m + 2)
    a2.lineTo(size - m - 5, m + 4)
    painter.drawPath(a2)

    painter.end()
    return QIcon(pix)

def render_repeat_icon(active=False, color="#94A3B8", active_color="#FF0080", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(active_color if active else color)
    pen = QPen(c, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    m = size * 0.22
    w = size - 2 * m
    h = size - 2 * m

    # Rounded rectangle loop
    r = 3.5
    rect = QRectF(m, m, w, h)
    painter.drawRoundedRect(rect, r, r)

    # Arrowhead on top edge pointing right
    ah = QPainterPath()
    ah.moveTo(m + w - 4, m - 3)
    ah.lineTo(m + w, m)
    ah.lineTo(m + w - 4, m + 3)
    painter.drawPath(ah)

    painter.end()
    return QIcon(pix)

def render_heart_icon(liked=False, color="#94A3B8", liked_color="#E11D48", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    w = float(size)
    h = float(size)

    # Create heart path
    path = QPainterPath()
    # Center top notch at (w/2, h*0.35)
    path.moveTo(w * 0.5, h * 0.35)
    path.cubicTo(w * 0.45, h * 0.15, w * 0.18, h * 0.15, w * 0.18, h * 0.42)
    path.cubicTo(w * 0.18, h * 0.62, w * 0.38, h * 0.78, w * 0.5, h * 0.90)
    path.cubicTo(w * 0.62, h * 0.78, w * 0.82, h * 0.62, w * 0.82, h * 0.42)
    path.cubicTo(w * 0.82, h * 0.15, w * 0.55, h * 0.15, w * 0.5, h * 0.35)
    path.closeSubpath()

    if liked:
        painter.fillPath(path, QBrush(QColor(liked_color)))
    else:
        pen = QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    painter.end()
    return QIcon(pix)

def render_volume_icon(vol=100, color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(c))

    # Speaker body
    m = size * 0.22
    path = QPainterPath()
    path.moveTo(m, size * 0.38)
    path.lineTo(m + 3, size * 0.38)
    path.lineTo(m + 7, size * 0.22)
    path.lineTo(m + 7, size * 0.78)
    path.lineTo(m + 3, size * 0.62)
    path.lineTo(m, size * 0.62)
    path.closeSubpath()
    painter.fillPath(path, QBrush(c))

    # Waves if vol > 0
    pen = QPen(c, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if vol > 0:
        painter.drawArc(QRectF(m + 5, size * 0.35, size * 0.30, size * 0.30), -55 * 16, 110 * 16)
    if vol > 50:
        painter.drawArc(QRectF(m + 4, size * 0.22, size * 0.55, size * 0.55), -55 * 16, 110 * 16)

    painter.end()
    return QIcon(pix)

def render_menu_icon(color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    x1 = size * 0.22
    x2 = size * 0.78
    painter.drawLine(QPointF(x1, size * 0.30), QPointF(x2, size * 0.30))
    painter.drawLine(QPointF(x1, size * 0.50), QPointF(x2, size * 0.50))
    painter.drawLine(QPointF(x1, size * 0.70), QPointF(x2, size * 0.70))

    painter.end()
    return QIcon(pix)

def render_trash_icon(color="#94A3B8", size=16) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    m = size * 0.2
    # Lid
    painter.drawLine(QPointF(m - 1, size * 0.3), QPointF(size - m + 1, size * 0.3))
    painter.drawLine(QPointF(size * 0.4, size * 0.2), QPointF(size * 0.6, size * 0.2))
    # Body
    path = QPainterPath()
    path.moveTo(m + 1, size * 0.35)
    path.lineTo(m + 2, size * 0.85)
    path.lineTo(size - m - 2, size * 0.85)
    path.lineTo(size - m - 1, size * 0.35)
    painter.drawPath(path)

    painter.end()
    return QIcon(pix)

def render_search_icon(color="#94A3B8", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    r = size * 0.30
    cx = size * 0.42
    cy = size * 0.42
    painter.drawEllipse(QPointF(cx, cy), r, r)

    # Handle
    dx = r * 0.7
    painter.drawLine(QPointF(cx + dx, cy + dx), QPointF(size * 0.85, size * 0.85))

    painter.end()
    return QIcon(pix)

def render_close_icon(color="#94A3B8", size=16) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    m = size * 0.25
    painter.drawLine(QPointF(m, m), QPointF(size - m, size - m))
    painter.drawLine(QPointF(size - m, m), QPointF(m, size - m))

    painter.end()
    return QIcon(pix)

def render_mic_icon(active=False, color="#94A3B8", active_color="#38BDF8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(active_color if active else color)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(c))

    # Mic capsule
    w = size * 0.32
    h = size * 0.48
    x = (size - w) / 2.0
    y = size * 0.16
    painter.drawRoundedRect(QRectF(x, y, w, h), w / 2.0, w / 2.0)

    # Mic cradle (arc)
    pen = QPen(c, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    arc_w = size * 0.52
    arc_h = size * 0.44
    arc_x = (size - arc_w) / 2.0
    arc_y = size * 0.25
    painter.drawArc(QRectF(arc_x, arc_y, arc_w, arc_h), -180 * 16, 180 * 16)

    # Mic stem & base
    stem_top = arc_y + arc_h
    stem_bottom = size * 0.85
    painter.drawLine(QPointF(size / 2.0, stem_top), QPointF(size / 2.0, stem_bottom))
    base_w = size * 0.36
    painter.drawLine(QPointF((size - base_w) / 2.0, stem_bottom), QPointF((size + base_w) / 2.0, stem_bottom))

    painter.end()
    return QIcon(pix)

def render_wave_nav_icon(color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    # 3 wave sine crests
    path = QPainterPath()
    m = size * 0.18
    w = size - 2 * m
    h = size - 2 * m
    mid_y = size / 2.0

    path.moveTo(m, mid_y)
    path.cubicTo(m + w * 0.25, mid_y - h * 0.5, m + w * 0.25, mid_y + h * 0.5, m + w * 0.5, mid_y)
    path.cubicTo(m + w * 0.75, mid_y - h * 0.5, m + w * 0.75, mid_y + h * 0.5, size - m, mid_y)
    painter.drawPath(path)

    # Lower subtle wave
    p2 = QPainterPath()
    y2 = mid_y + h * 0.35
    p2.moveTo(m + 2, y2)
    p2.cubicTo(m + w * 0.3, y2 - h * 0.3, m + w * 0.3, y2 + h * 0.3, m + w * 0.6, y2)
    p2.cubicTo(m + w * 0.8, y2 - h * 0.3, m + w * 0.8, y2 + h * 0.3, size - m - 2, y2)
    pen2 = QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen2)
    painter.drawPath(p2)

    painter.end()
    return QIcon(pix)

def render_stats_nav_icon(color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))

    m = size * 0.18
    avail_w = size - 2 * m
    bar_w = avail_w / 4.0
    spacing = bar_w * 0.35
    w = bar_w - spacing

    # 4 bars with different heights
    heights = [0.45, 0.90, 0.65, 0.30]
    for i, h_ratio in enumerate(heights):
        x = m + i * bar_w
        bar_h = (size - 2 * m) * h_ratio
        y = size - m - bar_h
        painter.drawRoundedRect(QRectF(x, y, w, bar_h), w * 0.4, w * 0.4)

    painter.end()
    return QIcon(pix)

def render_settings_icon(color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    cx = size / 2.0
    cy = size / 2.0
    r_outer = size * 0.36
    r_inner = size * 0.18

    # Outer circle
    painter.drawEllipse(QPointF(cx, cy), r_outer, r_outer)
    # Inner hole
    painter.drawEllipse(QPointF(cx, cy), r_inner, r_inner)

    # 6 gear teeth
    for i in range(6):
        angle = i * (math.pi / 3.0)
        x1 = cx + (r_outer - 1) * math.cos(angle)
        y1 = cy + (r_outer - 1) * math.sin(angle)
        x2 = cx + (r_outer + 3) * math.cos(angle)
        y2 = cy + (r_outer + 3) * math.sin(angle)
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    painter.end()
    return QIcon(pix)

def render_avatar_pixmap(size=36, text="Гость", bg_color="#7928CA", is_guest=True) -> QPixmap:
    # A real account/guest indicator, not the avatar clipped from the UI example.
    from core.theme_manager import get_system_theme_colors
    colors = get_system_theme_colors()
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Circle background
    path = QPainterPath()
    path.addEllipse(0.5, 0.5, float(size - 1), float(size - 1))
    if is_guest:
        bg = QColor(colors["bg_card"])
    else:
        bg = QColor(colors["accent_1"])
    painter.fillPath(path, bg)
    painter.setPen(QPen(QColor(colors["border"]), 1.2))
    painter.drawPath(path)

    if is_guest:
        # Silhouette
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#94A3B8")))
        # Head
        cx = size / 2.0
        head_r = size * 0.20
        painter.drawEllipse(QPointF(cx, size * 0.35), head_r, head_r)
        # Shoulders arc
        shoulders = QPainterPath()
        sh_w = size * 0.60
        sh_h = size * 0.35
        shoulders.addRoundedRect(QRectF(cx - sh_w / 2.0, size * 0.60, sh_w, sh_h), sh_h * 0.5, sh_h * 0.5)
        painter.setClipPath(path)
        painter.fillPath(shoulders, QBrush(QColor("#94A3B8")))
    else:
        # First letter of username
        initial = (text[:1] or "Я").upper()
        painter.setPen(QColor(colors.get("accent_text", "#101510")))
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(int(size * 0.45))
        painter.setFont(font)
        painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, initial)

    painter.end()
    return pix

def render_window_icon(color="#CBD5E1", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    # Window frame
    m = 2.0
    w = size - 2 * m
    h = size - 2 * m
    painter.drawRoundedRect(QRectF(m, m, w, h), 3.0, 3.0)

    # Titlebar line
    painter.drawLine(QPointF(m, m + h * 0.35), QPointF(m + w, m + h * 0.35))

    # Dot indicator in titlebar
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))
    painter.drawEllipse(QPointF(m + 3.5, m + h * 0.18), 1.5, 1.5)

    painter.end()
    return QIcon(pix)


def render_queue_icon(active=False, color="#9aaba4", active_color="#550000", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(active_color if active else color), 1.6,
                        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for y, end in ((0.25, 0.79), (0.49, 0.79), (0.73, 0.55)):
        painter.drawLine(QPointF(size * 0.2, size * y), QPointF(size * end, size * y))
    path = QPainterPath(QPointF(size * 0.69, size * 0.64))
    path.lineTo(size * 0.89, size * 0.78)
    path.lineTo(size * 0.69, size * 0.92)
    path.closeSubpath()
    painter.fillPath(path, QColor(active_color if active else color))
    painter.end()
    return QIcon(pix)


def render_sliders_icon(color="#9aaba4", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for y, x in ((0.26, 0.4), (0.5, 0.68), (0.74, 0.32)):
        painter.drawLine(QPointF(size * 0.15, size * y), QPointF(size * 0.85, size * y))
        painter.setBrush(QColor("#20271f"))
        painter.drawEllipse(QPointF(size * x, size * y), size * 0.08, size * 0.08)
    painter.end()
    return QIcon(pix)

def render_exit_icon(color="#EF4444", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Clean vector power / exit icon
    pen = QPen(QColor(color), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    cx = size / 2.0
    cy = size / 2.0
    r = size * 0.38

    # Power arc (gap at top)
    arc_rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
    painter.drawArc(arc_rect, 45 * 16, 270 * 16)

    # Power vertical stroke
    painter.drawLine(QPointF(cx, cy - r - 1.0), QPointF(cx, cy))

    painter.end()
    return QIcon(pix)

def render_cat_head_icon(color="#FFFFFF", size=24) -> QIcon:
    """Stylized gothic cat head outline icon matching Image 2 top-left logo."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    cx = size / 2.0
    cy = size / 2.0 + 1.0
    s = size / 24.0

    path = QPainterPath()
    # Left cheek
    path.moveTo(cx - 9 * s, cy + 2 * s)
    # Left ear
    path.lineTo(cx - 10 * s, cy - 8 * s)
    path.lineTo(cx - 4 * s, cy - 4 * s)
    # Top of head
    path.quadTo(cx, cy - 5 * s, cx + 4 * s, cy - 4 * s)
    # Right ear
    path.lineTo(cx + 10 * s, cy - 8 * s)
    path.lineTo(cx + 9 * s, cy + 2 * s)
    # Right cheek to chin
    path.quadTo(cx + 10 * s, cy + 8 * s, cx, cy + 9 * s)
    path.quadTo(cx - 10 * s, cy + 8 * s, cx - 9 * s, cy + 2 * s)
    path.closeSubpath()
    painter.drawPath(path)

    # Eyes (two cute slits/dots)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(c))
    painter.drawEllipse(QRectF(cx - 5.5 * s, cy + 0.5 * s, 2.5 * s, 3.5 * s))
    painter.drawEllipse(QRectF(cx + 3.0 * s, cy + 0.5 * s, 2.5 * s, 3.5 * s))

    # Whiskers
    w_pen = QPen(c, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(w_pen)
    painter.drawLine(QPointF(cx - 5 * s, cy + 4 * s), QPointF(cx - 11 * s, cy + 4 * s))
    painter.drawLine(QPointF(cx + 5 * s, cy + 4 * s), QPointF(cx + 11 * s, cy + 4 * s))

    painter.end()
    return QIcon(pix)

def render_home_icon(color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    cx = size / 2.0
    m = size * 0.2
    w = size - 2 * m
    h = size - 2 * m

    # Roof & house path
    path = QPainterPath()
    path.moveTo(m, m + h * 0.45)
    path.lineTo(cx, m)
    path.lineTo(size - m, m + h * 0.45)
    path.lineTo(size - m - 1.5, size - m)
    path.lineTo(cx + 2.5, size - m)
    path.lineTo(cx + 2.5, size - m - h * 0.35)
    path.lineTo(cx - 2.5, size - m - h * 0.35)
    path.lineTo(cx - 2.5, size - m)
    path.lineTo(m + 1.5, size - m)
    path.closeSubpath()
    painter.drawPath(path)

    painter.end()
    return QIcon(pix)

def render_library_icon(color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    m = size * 0.2
    # Book 1 (vertical)
    painter.drawRoundedRect(QRectF(m, m, size * 0.16, size - 2 * m), 1.5, 1.5)
    # Book 2 (vertical)
    painter.drawRoundedRect(QRectF(m + size * 0.22, m, size * 0.16, size - 2 * m), 1.5, 1.5)
    # Book 3 (slanted)
    p3 = QPainterPath()
    p3.moveTo(m + size * 0.46, size - m)
    p3.lineTo(m + size * 0.60, size - m)
    p3.lineTo(m + size * 0.74, m + 2)
    p3.lineTo(m + size * 0.60, m + 2)
    p3.closeSubpath()
    painter.drawPath(p3)

    painter.end()
    return QIcon(pix)

def render_plus_icon(color="#94A3B8", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    cx = size / 2.0
    cy = size / 2.0
    d = size * 0.28
    painter.drawLine(QPointF(cx - d, cy), QPointF(cx + d, cy))
    painter.drawLine(QPointF(cx, cy - d), QPointF(cx, cy + d))

    painter.end()
    return QIcon(pix)

def render_bell_icon(color="#94A3B8", size=20) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    cx = size / 2.0
    top_y = size * 0.22
    bot_y = size * 0.72

    path = QPainterPath()
    path.moveTo(cx, top_y)
    path.cubicTo(cx - 3, top_y, cx - 6, top_y + 4, cx - 6, bot_y - 2)
    path.lineTo(cx - 8, bot_y)
    path.lineTo(cx + 8, bot_y)
    path.lineTo(cx + 6, bot_y - 2)
    path.cubicTo(cx + 6, top_y + 4, cx + 3, top_y, cx, top_y)
    path.closeSubpath()
    painter.drawPath(path)

    # Clapper
    painter.drawArc(QRectF(cx - 2.5, bot_y - 1, 5, 4), 180 * 16, 180 * 16)

    painter.end()
    return QIcon(pix)

def render_chevron_left_icon(color="#94A3B8", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    cx = size / 2.0
    cy = size / 2.0
    d = size * 0.22
    painter.drawLine(QPointF(cx + d * 0.6, cy - d), QPointF(cx - d * 0.6, cy))
    painter.drawLine(QPointF(cx - d * 0.6, cy), QPointF(cx + d * 0.6, cy + d))

    painter.end()
    return QIcon(pix)

def render_chevron_right_icon(color="#94A3B8", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    cx = size / 2.0
    cy = size / 2.0
    d = size * 0.22
    painter.drawLine(QPointF(cx - d * 0.6, cy - d), QPointF(cx + d * 0.6, cy))
    painter.drawLine(QPointF(cx + d * 0.6, cy), QPointF(cx - d * 0.6, cy + d))

    painter.end()
    return QIcon(pix)

def render_options_icon(color="#94A3B8", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(QColor(color)))

    cy = size / 2.0
    r = 1.8
    painter.drawEllipse(QPointF(size * 0.25, cy), r, r)
    painter.drawEllipse(QPointF(size * 0.50, cy), r, r)
    painter.drawEllipse(QPointF(size * 0.75, cy), r, r)

    painter.end()
    return QIcon(pix)

def render_fullscreen_icon(color="#94A3B8", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    pen = QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    m = size * 0.22
    w = size - 2 * m
    d = size * 0.18

    # Top-left corner
    painter.drawLine(QPointF(m, m + d), QPointF(m, m))
    painter.drawLine(QPointF(m, m), QPointF(m + d, m))

    # Top-right corner
    painter.drawLine(QPointF(m + w - d, m), QPointF(m + w, m))
    painter.drawLine(QPointF(m + w, m), QPointF(m + w, m + d))

    # Bottom-left corner
    painter.drawLine(QPointF(m, m + w - d), QPointF(m, m + w))
    painter.drawLine(QPointF(m, m + w), QPointF(m + d, m + w))

    # Bottom-right corner
    painter.drawLine(QPointF(m + w - d, m + w), QPointF(m + w, m + w))
    painter.drawLine(QPointF(m + w, m + w), QPointF(m + w, m + w - d))

    painter.end()
    return QIcon(pix)

def render_lyrics_booklet_icon(active=False, color="#94A3B8", active_color="#EF4444", size=18) -> QIcon:
    """Lyrics booklet icon matching Image 2 (two overlapping cards with text lines)."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(active_color if active else color)
    pen = QPen(c, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    # Back card
    painter.drawRoundedRect(QRectF(size * 0.12, size * 0.18, size * 0.44, size * 0.60), 1.5, 1.5)

    # Front card (shifted to right)
    painter.setBrush(QColor("#13151B"))
    painter.drawRoundedRect(QRectF(size * 0.34, size * 0.26, size * 0.54, size * 0.64), 1.5, 1.5)

    # Inside text lines for lyrics
    painter.setPen(QPen(c, 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawLine(QPointF(size * 0.46, size * 0.44), QPointF(size * 0.74, size * 0.44))
    painter.drawLine(QPointF(size * 0.46, size * 0.58), QPointF(size * 0.74, size * 0.58))
    painter.drawLine(QPointF(size * 0.46, size * 0.72), QPointF(size * 0.66, size * 0.72))

    painter.end()
    return QIcon(pix)

def render_favorite_box_icon(color="#94A3B8", size=18) -> QIcon:
    """A light, outlined heart; no solid emoji-like tile or font glyph."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    painter.scale(size / 24.0, size / 24.0)
    painter.setPen(QPen(QColor(color), 1.7, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    heart = QPainterPath()
    heart.moveTo(12, 7)
    heart.cubicTo(8, 1.5, 2.5, 4, 3, 9)
    heart.cubicTo(3.5, 13, 7.5, 16.5, 12, 20)
    heart.cubicTo(16.5, 16.5, 20.5, 13, 21, 9)
    heart.cubicTo(21.5, 4, 16, 1.5, 12, 7)
    heart.closeSubpath()
    painter.drawPath(heart)
    painter.end()
    return QIcon(pix)


def render_playlist_icon(color="#94A3B8", size=18) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)
    painter.setPen(QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for y, end in ((5, 19), (10, 13), (15, 10)):
        painter.drawLine(QPointF(3, y), QPointF(end, y))
    painter.drawLine(QPointF(18, 12), QPointF(18, 20))
    painter.drawLine(QPointF(18, 12), QPointF(21, 11))
    painter.setBrush(QColor(color))
    painter.drawEllipse(QRectF(13, 18, 5, 3.5))
    painter.end()
    return QIcon(pix)


def render_speedometer_icon(color="#94A3B8", size=18) -> QIcon:
    """Square view box and proportional strokes keep the gauge undistorted."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24.0, size / 24.0)
    painter.setPen(QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawArc(QRectF(3, 3, 18, 18), -35 * 16, 250 * 16)
    for angle in (35, 90, 145):
        radians = math.radians(angle)
        painter.drawLine(QPointF(12 + 6.7 * math.cos(radians), 12 - 6.7 * math.sin(radians)),
                         QPointF(12 + 8.4 * math.cos(radians), 12 - 8.4 * math.sin(radians)))
    painter.drawLine(QPointF(12, 13), QPointF(17, 8))
    painter.setBrush(QColor(color))
    painter.drawEllipse(QPointF(12, 13), 1.4, 1.4)
    painter.end()
    return QIcon(pix)


def _cache_rendered(fn):
    """Rendered icons are immutable; cache them by arguments.

    Theme changes only alter the colour argument, so the cache stays small and
    every nav button/heart toggle becomes a dict lookup instead of re-painting.
    """
    cache = {}

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            key = (args, tuple(sorted(kwargs.items())))
            cached = cache.get(key)
        except TypeError:
            return fn(*args, **kwargs)
        if cached is None:
            cached = fn(*args, **kwargs)
            if len(cache) >= 512:
                cache.clear()
            cache[key] = cached
        return cached

    return wrapper


for _name, _function in list(globals().items()):
    if _name.startswith("render_") and callable(_function):
        globals()[_name] = _cache_rendered(_function)

