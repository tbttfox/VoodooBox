# Copyright 2016, Blur Studio
#
# This file is part of Simplex.
#
# Simplex is free software: you can redistribute it and/or modify
# it under the terms of the GNU Lesser General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Simplex is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with Simplex.  If not, see <http://www.gnu.org/licenses/>.
#
# VoodooBox changes from the Stacker/Simplex copy:
#   * imports go through the PySide6/PySide2 shim
#   * the DragType checks compare against DRAG_NONE explicitly. Enum members
#     are always truthy, so `if self._dragType:` used to emit dragPressed on
#     every mouse move before the start threshold was crossed
#   * the screen lookup uses the top-level window's handle (a viewport has none)
#   * `dragStartPos` exposes where the drag began, in parent coordinates
from __future__ import annotations

from enum import Enum

from .qt import QtCore, QtGui, QtWidgets, Qt, Signal, eventGlobalPos, eventPos

QEvent = QtCore.QEvent
QObject = QtCore.QObject
QPoint = QtCore.QPoint
QCursor = QtGui.QCursor
QGuiApplication = QtGui.QGuiApplication
QMouseEvent = QtGui.QMouseEvent
QApplication = QtWidgets.QApplication


class DragType(Enum):
    DRAG_NONE = 0
    DRAG_HORIZONTAL = 1
    DRAG_VERTICAL = 2


class DragCursor(Enum):
    CURSOR_NONE = 0
    CURSOR_BLANK = 1
    CURSOR_ARROWS = 2


class DragFilter(QObject):
    """Event filter that gives click/drag on a widget slider-style interaction.

    Signals:
        dragPressed(): the drag passed startSensitivity
        dragTick(int, float): number of ticks, tick multiplier. Emitted after
            dragPressed every time the drag passes dragSensitivity
        dragReleased(): the mouse was released after dragPressed

    Options: dragSensitivity, startSensitivity, cursorLock, wrapBoundary,
    dragCursor, dragButton, fastModifier/fastMultiplier, slowModifier/slowDivisor.
    See the Simplex original for full documentation.
    """

    DRAG_ENABLED = 0

    dragTick = Signal(int, float)
    dragPressed = Signal()
    dragReleased = Signal()

    def __init__(self, parent):
        self._parent = parent
        super().__init__(parent)

        self.dragSensitivity = 5
        self.startSensitivity = 10
        self.cursorLock = False
        self.wrapBoundary = 10
        self.dragCursor = DragCursor.CURSOR_ARROWS
        self.dragButton = Qt.MouseButton.MiddleButton

        self.fastModifier = Qt.KeyboardModifier.ControlModifier
        self.slowModifier = Qt.KeyboardModifier.ShiftModifier
        self.fastMultiplier = 5.0
        self.slowDivisor = 5.0

        self._lastPos = None
        self._leftover = 0.0
        self._dragStart = None
        self._dragType = DragType.DRAG_NONE
        self._overridden = False
        self._screen = None
        self._isDragging = False

    @property
    def dragStartPos(self):
        """Where the current drag began, in the parent's coordinates (or None)."""
        return self._dragStart

    def doOverrideCursor(self):
        if self._overridden:
            return
        if self.dragCursor == DragCursor.CURSOR_BLANK:
            QApplication.setOverrideCursor(Qt.CursorShape.BlankCursor)
        elif self.dragCursor == DragCursor.CURSOR_ARROWS:
            if self._dragType == DragType.DRAG_VERTICAL:
                QApplication.setOverrideCursor(Qt.CursorShape.SizeVerCursor)
            else:
                QApplication.setOverrideCursor(Qt.CursorShape.SizeHorCursor)
        self._overridden = True

    def restoreOverrideCursor(self):
        if not self._overridden:
            return
        QApplication.restoreOverrideCursor()
        self._overridden = False

    def doDrag(self, o, e):
        delta = 0.0
        epos = eventPos(e)
        if self._lastPos is not None:
            if self._dragType == DragType.DRAG_HORIZONTAL:
                delta = epos.x() - self._lastPos.x()
            else:
                delta = self._lastPos.y() - epos.y()

        self._leftover += delta
        self._lastPos = epos

        count = int(self._leftover / self.dragSensitivity)
        if count:
            mul = 1.0
            if e.modifiers() & self.fastModifier:
                mul = self.fastMultiplier
            elif e.modifiers() & self.slowModifier:
                mul = 1.0 / self.slowDivisor
            self.dragTick.emit(count, mul)

        # Keep the sign of the leftover when the drag goes negative
        neg = self._leftover < 0
        self._leftover %= self.dragSensitivity
        if neg and self._leftover > 0:
            self._leftover -= self.dragSensitivity

        if self.cursorLock:
            if self._dragStart is not None and self._parent is not None:
                QCursor.setPos(self._parent.mapToGlobal(self._dragStart))
                self._lastPos = self._dragStart
            return

        if self._screen is None:
            return
        r = self._screen
        b = self.wrapBoundary
        gp = eventGlobalPos(e)
        p = QPoint(gp)
        # when wrapping, land 2*boundary in from the other edge so we don't loop
        if p.x() > r.right() - b:
            p.setX(r.left() + 2 * b)
        if p.x() < r.left() + b:
            p.setX(r.right() - 2 * b)
        if p.y() > r.bottom() - b:
            p.setY(r.top() + 2 * b)
        if p.y() < r.top() + b:
            p.setY(r.bottom() - 2 * b)

        if p != gp:
            QCursor.setPos(p)
            self._leftover = 0
            self._lastPos = self._parent.mapFromGlobal(p) if self._parent is not None else None

    def getCurrentScreen(self, globalPos):
        screen = QGuiApplication.screenAt(globalPos)
        if screen is None and self._parent is not None:
            handle = self._parent.window().windowHandle()
            screen = handle.screen() if handle is not None else None
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        self._screen = screen.availableGeometry()
        return self._screen

    def startDrag(self, o, e):
        epos = eventPos(e)
        if self._dragStart is None:
            self._dragStart = epos
            self.getCurrentScreen(eventGlobalPos(e))

        if abs(epos.x() - self._dragStart.x()) > self.startSensitivity:
            self._dragType = DragType.DRAG_HORIZONTAL
        elif abs(epos.y() - self._dragStart.y()) > self.startSensitivity:
            self._dragType = DragType.DRAG_VERTICAL

        if self._dragType != DragType.DRAG_NONE:
            self._leftover = 0
            self._lastPos = epos
            self.dragPressed.emit()
            self.doOverrideCursor()

    def endDragging(self):
        wasDragging = self._dragType != DragType.DRAG_NONE
        self.restoreOverrideCursor()
        self._dragType = DragType.DRAG_NONE
        self._lastPos = None
        self._dragStart = None
        self._screen = None
        if wasDragging:
            self.dragReleased.emit()

    def eventFilter(self, o, e):
        # Qt can call into a half-deleted filter during teardown
        if not hasattr(self, "DRAG_ENABLED"):
            return False
        t = e.type()
        if t == QEvent.Type.MouseMove:
            if self._isDragging:
                try:
                    if self._dragType != DragType.DRAG_NONE:
                        self.doDrag(o, e)
                    elif e.buttons() & self.dragButton:
                        self.startDrag(o, e)
                except Exception:
                    self.restoreOverrideCursor()
                    raise
                return True
        elif t == QEvent.Type.MouseButtonRelease:
            if e.button() & self.dragButton:
                self._isDragging = False
                self.endDragging()
                return True
        elif t == QEvent.Type.MouseButtonPress:
            if e.button() & self.dragButton:
                self._isDragging = True
                self._dragStart = eventPos(e)
                self.getCurrentScreen(eventGlobalPos(e))
                return True
        return super().eventFilter(o, e)
