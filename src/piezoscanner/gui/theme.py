"""Flat theme for the scanner GUI: a Qt stylesheet plus matching pyqtgraph
colours, so plots look like part of the app rather than bolted on."""

from __future__ import annotations

ACCENT = "#3d8bfd"
ACCENT_HOVER = "#5c9fff"
ACCENT_PRESSED = "#2f70d6"
DANGER = "#e5484d"
DANGER_HOVER = "#f2696d"

_DARK_BG = "#1e2124"
_DARK_PANEL = "#26292d"
_DARK_PANEL_ALT = "#2e3236"
_DARK_BORDER = "#3a3e43"
_DARK_TEXT = "#e6e8eb"
_DARK_TEXT_MUTED = "#9aa1a9"

_LIGHT_BG = "#f4f5f7"
_LIGHT_PANEL = "#ffffff"
_LIGHT_PANEL_ALT = "#eceef1"
_LIGHT_BORDER = "#d6d9de"
_LIGHT_TEXT = "#1c1f23"
_LIGHT_TEXT_MUTED = "#5b6169"


def _build_qss(*, bg, panel, panel_alt, border, text, text_muted) -> str:
    return f"""
    * {{
        font-family: "Segoe UI", "Inter", sans-serif;
        font-size: 10.5pt;
        color: {text};
    }}
    QMainWindow, QDialog {{ background: {bg}; }}
    QWidget {{ background: transparent; }}

    QGroupBox {{
        background: {panel};
        border: 1px solid {border};
        border-radius: 8px;
        margin-top: 14px;
        padding: 10px 8px 8px 8px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 6px;
        color: {text_muted};
    }}

    QLabel {{ background: transparent; }}
    QLabel[muted="true"] {{ color: {text_muted}; }}

    QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
        background: {panel_alt};
        border: 1px solid {border};
        border-radius: 5px;
        padding: 4px 6px;
        selection-background-color: {ACCENT};
    }}
    QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
        border: 1px solid {ACCENT};
    }}
    QComboBox::drop-down {{ border: none; width: 18px; }}
    QComboBox QAbstractItemView {{
        background: {panel_alt};
        border: 1px solid {border};
        selection-background-color: {ACCENT};
    }}

    QPushButton {{
        background: {panel_alt};
        border: 1px solid {border};
        border-radius: 6px;
        padding: 6px 12px;
    }}
    QPushButton:hover {{ border: 1px solid {ACCENT}; }}
    QPushButton:pressed {{ background: {border}; }}
    QPushButton:disabled {{ color: {text_muted}; }}

    QPushButton#primaryAction {{
        background: {ACCENT};
        border: 1px solid {ACCENT};
        color: white;
        font-weight: 600;
        padding: 9px 12px;
        border-radius: 7px;
    }}
    QPushButton#primaryAction:hover {{ background: {ACCENT_HOVER}; border-color: {ACCENT_HOVER}; }}
    QPushButton#primaryAction:pressed {{ background: {ACCENT_PRESSED}; }}

    QPushButton#dangerAction {{
        background: {DANGER};
        border: 1px solid {DANGER};
        color: white;
        font-weight: 600;
        padding: 9px 12px;
        border-radius: 7px;
    }}
    QPushButton#dangerAction:hover {{ background: {DANGER_HOVER}; border-color: {DANGER_HOVER}; }}

    QPushButton#chipButton {{
        border-radius: 12px;
        padding: 3px 10px;
        background: {panel_alt};
    }}

    QCheckBox::indicator {{
        width: 15px; height: 15px;
        border-radius: 4px;
        border: 1px solid {border};
        background: {panel_alt};
    }}
    QCheckBox::indicator:checked {{
        background: {ACCENT};
        border: 1px solid {ACCENT};
    }}

    QTabWidget::pane {{
        border: 1px solid {border};
        border-radius: 8px;
        background: {panel};
        top: -1px;
    }}
    QTabBar::tab {{
        background: transparent;
        padding: 7px 16px;
        margin-right: 2px;
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
        color: {text_muted};
    }}
    QTabBar::tab:selected {{
        background: {panel};
        color: {text};
        font-weight: 600;
        border: 1px solid {border};
        border-bottom: none;
    }}
    QTabBar::tab:hover {{ color: {text}; }}

    QScrollArea {{ border: none; }}
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 0;
    }}
    QScrollBar::handle:vertical {{
        background: {border};
        border-radius: 5px;
        min-height: 24px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}

    QProgressBar {{
        background: {panel_alt};
        border: 1px solid {border};
        border-radius: 6px;
        text-align: center;
        height: 16px;
    }}
    QProgressBar::chunk {{
        background: {ACCENT};
        border-radius: 5px;
    }}

    QStatusBar {{
        background: {panel};
        border-top: 1px solid {border};
    }}
    QMenuBar {{ background: {panel}; border-bottom: 1px solid {border}; }}
    QMenuBar::item:selected {{ background: {panel_alt}; }}
    QMenu {{ background: {panel}; border: 1px solid {border}; }}
    QMenu::item:selected {{ background: {ACCENT}; color: white; }}

    QSlider::groove:horizontal {{
        height: 4px;
        background: {border};
        border-radius: 2px;
    }}
    QSlider::handle:horizontal {{
        background: {ACCENT};
        width: 15px;
        margin: -6px 0;
        border-radius: 7px;
    }}

    QLabel[section="true"] {{
        color: {text_muted};
        font-size: 9pt;
        font-weight: 600;
        letter-spacing: 1px;
        padding-top: 8px;
    }}
    QLabel[readout="true"] {{
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 12pt;
    }}
    QLabel[big="true"] {{
        font-family: "Cascadia Mono", "Consolas", monospace;
        font-size: 20pt;
        font-weight: 600;
    }}
    QWidget#pane {{ background: {bg}; }}
    QFrame#sidebar {{ background: {panel}; border-right: 1px solid {border}; }}
    QFrame[hline="true"] {{ background: {border}; max-height: 1px; border: none; }}
    QToolButton {{
        background: {panel_alt};
        border: 1px solid {border};
        border-radius: 5px;
        padding: 3px 6px;
    }}
    QToolButton:hover {{ border: 1px solid {ACCENT}; }}
    QToolButton:checked {{ background: {ACCENT}; border-color: {ACCENT}; color: white; }}
    QDockWidget {{ titlebar-close-icon: none; }}
    QDockWidget::title {{
        background: {panel};
        padding: 5px 8px;
        border-bottom: 1px solid {border};
    }}
    QTableWidget {{ background: {panel_alt}; gridline-color: {border}; border: 1px solid {border}; }}
    QHeaderView::section {{ background: {panel}; border: none; padding: 4px; color: {text_muted}; }}

    QToolTip {{
        background: {panel_alt};
        color: {text};
        border: 1px solid {border};
        padding: 4px;
    }}
    """


DARK_QSS = _build_qss(
    bg=_DARK_BG, panel=_DARK_PANEL, panel_alt=_DARK_PANEL_ALT,
    border=_DARK_BORDER, text=_DARK_TEXT, text_muted=_DARK_TEXT_MUTED,
)

LIGHT_QSS = _build_qss(
    bg=_LIGHT_BG, panel=_LIGHT_PANEL, panel_alt=_LIGHT_PANEL_ALT,
    border=_LIGHT_BORDER, text=_LIGHT_TEXT, text_muted=_LIGHT_TEXT_MUTED,
)


# Trace colours: inputs bright and distinct, commanded outputs muted.
INPUT_COLORS = ("#4cc9f0", "#ff7aa2", "#ffd166", "#06d6a0")
OUTPUT_COLORS = ("#b8bec6", "#8d949c", "#6c737b")


def plot_colors(dark: bool) -> dict:
    if dark:
        return dict(bg=_DARK_PANEL, fg=_DARK_TEXT_MUTED, grid=_DARK_BORDER, text=_DARK_TEXT)
    return dict(bg=_LIGHT_PANEL, fg=_LIGHT_TEXT_MUTED, grid=_LIGHT_BORDER, text=_LIGHT_TEXT)


def style_plot(widget, plot_item, dark: bool) -> None:
    """Theme a pyqtgraph GraphicsView/PlotWidget and its PlotItem in place."""
    import pyqtgraph as pg

    c = plot_colors(dark)
    widget.setBackground(c["bg"])
    for name in ("left", "bottom", "right", "top"):
        ax = plot_item.getAxis(name)
        ax.setPen(pg.mkPen(c["grid"]))
        ax.setTextPen(pg.mkPen(c["fg"]))
