"""Corner overlay widget for the viewport.

The brief requires the render time and the active visualization channel to sit in
the top right corner.  Drawing them with Qt widgets instead of GPU text keeps the
rectangular minimalist look, avoids a font atlas in the renderer, and makes the
text assertable from tests.

:class:`StatusOverlay` parents itself into a host widget and floats above it,
following every resize.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget

from . import theme

#: Overlay margin from the host's top right corner, in pixels.
MARGIN = 6


class StatusOverlay(QWidget):
    """Stack of rectangular labels pinned to the top right of a host widget."""

    def __init__(self, host: Optional[QWidget] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent if parent is not None else host)
        self._host: Optional[QWidget] = host if host is not None else parent
        self._frame_ms = 0.0
        self._channel = "shade"
        self._idle = True
        self._items = 0
        self._pinned = True

        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)

        mono = QFont("Consolas")
        mono.setStyleHint(QFont.Monospace)
        mono.setPointSize(9)

        self.time_label = _make_label("RENDER   0.00 ms", mono, self)
        self.channel_label = _make_label("CHANNEL  shade", mono, self)
        self.state_label = _make_label("IDLE", mono, self)

        layout.addWidget(self.time_label)
        layout.addWidget(self.channel_label)
        layout.addWidget(self.state_label)

        self.setStyleSheet(
            "StatusOverlay {{ background: {dark}; border: 1px solid {accent};"
            " border-radius: 0; }}"
            "StatusOverlay QLabel {{ background: transparent; color: {accent};"
            " border: none; border-radius: 0; }}".format(
                dark=theme.PALETTE["bg_dark"], accent=theme.ACCENT))

        if self._host is not None:
            self._host.installEventFilter(self)
            self.reposition()

    # ------------------------------------------------------------------ attach
    def attach_to(self, host: QWidget) -> None:
        """Re-parent onto ``host`` and start tracking its size."""
        if self._host is host:
            return
        if self._host is not None:
            self._host.removeEventFilter(self)
        self._host = host
        self.setParent(host)
        host.installEventFilter(self)
        self.reposition()
        self.show()

    def host(self) -> Optional[QWidget]:
        return self._host

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # Qt can deliver a host Resize while this object is still being built (the
        # reparent inside super().__init__ activates the host) or after teardown,
        # so the state lookup must not assume __init__ completed.
        host = getattr(self, "_host", None)
        if host is not None and watched is host:
            if event.type() in (QEvent.Resize, QEvent.Show):
                self.reposition()
        return False

    # ------------------------------------------------------------------- state
    def set_frame_ms(self, value: float) -> None:
        self._frame_ms = float(value)
        self.time_label.setText("RENDER {0:7.2f} ms".format(self._frame_ms))

    def frame_ms(self) -> float:
        return self._frame_ms

    def set_channel(self, name: str) -> None:
        self._channel = str(name)
        self.channel_label.setText("CHANNEL {0}".format(_clip(self._channel, 14)))

    def channel(self) -> str:
        return self._channel

    def set_idle(self, idle: bool) -> None:
        self._idle = bool(idle)
        self.state_label.setText("IDLE" if self._idle else "ACTIVE")
        color = theme.PALETTE["fg_dim"] if self._idle else theme.ACCENT
        self.state_label.setStyleSheet("color: {0}; background: transparent;"
                                       "border: none;".format(color))

    def is_idle(self) -> bool:
        return self._idle

    def set_item_count(self, count: int) -> None:
        self._items = int(count)
        self.state_label.setText(("IDLE" if self._idle else "ACTIVE")
                                 + " {0}".format(self._items))

    def status_text(self) -> str:
        """Single line, ASCII, used by tests and the CLI stats output."""
        return "{0}|{1}|{2}".format(
            self.time_label.text().strip(),
            self.channel_label.text().strip(),
            self.state_label.text().strip())

    def values(self) -> Dict[str, Any]:
        return {
            "frame_ms": self._frame_ms,
            "channel": self._channel,
            "idle": self._idle,
            "items": self._items,
            "text": self.status_text(),
        }

    # ------------------------------------------------------------- geometry
    def reposition(self) -> None:
        """Pin the overlay to the host's top right corner."""
        host = getattr(self, "_host", None)
        if host is None:
            return
        self.adjustSize()
        width = max(self.sizeHint().width(), self.minimumWidth())
        height = max(self.sizeHint().height(), 1)
        x = max(MARGIN, host.width() - width - MARGIN)
        self.setGeometry(x, MARGIN, width, height)
        self.raise_()

    def set_pinned(self, pinned: bool) -> None:
        self._pinned = bool(pinned)

    def overlay_geometry(self) -> Dict[str, int]:
        rect = self.geometry()
        return {"x": rect.x(), "y": rect.y(),
                "width": rect.width(), "height": rect.height()}

    def is_top_right(self) -> bool:
        """True when the box hugs the host's top right, tolerance 2px."""
        host = self._host
        if host is None:
            return False
        rect = self.geometry()
        near_right = abs(host.width() - (rect.x() + rect.width())) <= MARGIN + 2
        return bool(near_right and rect.y() <= MARGIN + 2)


def _make_label(text: str, font: QFont, parent: QWidget) -> QLabel:
    label = QLabel(text, parent)
    label.setFont(font)
    label.setTextFormat(Qt.PlainText)
    label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    return label


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 1)] + "~"
