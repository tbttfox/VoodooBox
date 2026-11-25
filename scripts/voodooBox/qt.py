"""Qt binding shim: PySide6 first (Maya 2025+), PySide2 fallback (Maya 2017-2024)."""

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt, Signal
    from PySide6.QtGui import QAction, QActionGroup, QKeySequence, QShortcut

    import shiboken6 as shiboken

    QT_MAJOR = 6
except ImportError:  # pragma: no cover - exercised only on older Maya
    from PySide2 import QtCore, QtGui, QtWidgets
    from PySide2.QtCore import Qt, Signal
    from PySide2.QtGui import QKeySequence
    from PySide2.QtWidgets import QAction, QActionGroup, QShortcut

    import shiboken2 as shiboken

    QT_MAJOR = 5


def eventPos(e):
    """Widget-local position of a mouse event as a QPoint."""
    if hasattr(e, "position"):
        return e.position().toPoint()
    return e.pos()


def eventGlobalPos(e):
    """Global position of a mouse event as a QPoint."""
    if hasattr(e, "globalPosition"):
        return e.globalPosition().toPoint()
    return e.globalPos()


__all__ = [
    "QtCore",
    "QtGui",
    "QtWidgets",
    "Qt",
    "Signal",
    "QAction",
    "QActionGroup",
    "QKeySequence",
    "QShortcut",
    "shiboken",
    "QT_MAJOR",
    "eventPos",
    "eventGlobalPos",
]
