"""Tree view for VoodooBox: Channel Box style editing and middle-drag."""

import maya.api.OpenMayaUI as omui
from maya import cmds

from .delegate import VoodooDelegate
from .dragFilter import DragFilter
from .matrixEditor import MatrixEditor
from .model import DRAG_KINDS, NAME_COL, VALUE_COL
from .qt import QtCore, QtGui, QtWidgets, Qt, eventGlobalPos, eventPos, shiboken

QEvent = QtCore.QEvent
_MOUSE_EVENTS = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease)


class EditorForwarder(QtCore.QObject):
    """Installed on value editors, which sit on top of the viewport and would otherwise
    swallow its input: middle-drags go to the view's DragFilter, Up/Down to the tree."""

    def __init__(self, view):
        super(EditorForwarder, self).__init__(view)
        self.view = view

    def eventFilter(self, o, e):
        t = e.type()
        f = self.view.dragFilter
        if t in _MOUSE_EVENTS and (e.button() == f.dragButton or e.buttons() & f.dragButton or f._isDragging):
            vp = self.view.viewport()
            pos = QtCore.QPointF(o.mapTo(vp, eventPos(e)))
            fwd = QtGui.QMouseEvent(t, pos, QtCore.QPointF(eventGlobalPos(e)), e.button(), e.buttons(), e.modifiers())
            return f.eventFilter(vp, fwd)
        if t == QEvent.Type.KeyPress and e.key() in (Qt.Key_Up, Qt.Key_Down):
            self.view.setFocus()  # focus out commits a typed edit and closes the editor
            self.view.keyPressEvent(e)
            return True
        return False


class ViewportDragFilter(DragFilter):
    """DragFilter for a Maya 3D viewport. Takes the middle button only when canStart(event)
    allows it; every other press and release goes through to Maya untouched."""

    def __init__(self, parent, canStart):
        super(ViewportDragFilter, self).__init__(parent)
        self.canStart = canStart

    def eventFilter(self, o, e):
        if not hasattr(self, "DRAG_ENABLED"):  # half-deleted during teardown
            return False
        t = e.type()
        if not self._isDragging and t in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            if t == QEvent.Type.MouseButtonRelease or not (e.button() & self.dragButton) or not self.canStart(e):
                return False
        return super(ViewportDragFilter, self).eventFilter(o, e)


class VoodooView(QtWidgets.QTreeView):
    def __init__(self, model, config, parent=None):
        super(VoodooView, self).__init__(parent)
        self.config = config
        self.setModel(model)
        self.setItemDelegate(VoodooDelegate(self))
        self.setUniformRowHeights(True)
        self.setIndentation(12)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectItems)
        self.editorForwarder = EditorForwarder(self)
        self.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.DoubleClicked
            | QtWidgets.QAbstractItemView.EditTrigger.SelectedClicked
            | QtWidgets.QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        # Columns always fill the viewport: a panel resize goes to the name column,
        # a divider drag goes to the value column (see _syncColumns).
        self.header().setStretchLastSection(False)
        self.header().setMinimumSectionSize(40)
        self._valueFitted = False
        self._syncingColumns = False
        self._autoEditPending = False
        self.setColumnWidth(NAME_COL, 170)
        self.header().sectionResized.connect(self._onSectionResized)

        # The delegate paints selection itself; keep the branch area neutral too.
        pal = self.palette()
        pal.setColor(QtGui.QPalette.ColorRole.Highlight, QtGui.QColor(0, 0, 0, 0))
        pal.setColor(QtGui.QPalette.ColorRole.HighlightedText, pal.color(QtGui.QPalette.ColorRole.Text))
        self.setPalette(pal)

        model.rowsInserted.connect(self._onRowsInserted)

        self.dragFilter = DragFilter(self.viewport())
        self.viewport().installEventFilter(self.dragFilter)
        self.dragFilter.dragPressed.connect(self._dragPressed)
        self.dragFilter.dragTick.connect(self._dragTick)
        self.dragFilter.dragReleased.connect(self._dragReleased)
        self._dragDelta = 0.0
        self._dragChunkOpen = False
        self._viewportFilters = {}  # 3D viewport widget pointer -> ViewportDragFilter
        self.applyDragSettings()
        self.selectionModel().selectionChanged.connect(self._onSelectionChanged)

    # ------------------------------------------------------------ items

    def selectedItems(self, column=None):
        """Items with a selected cell (in `column` only, if given)."""
        out, seen = [], set()
        for idx in self.selectionModel().selectedIndexes():
            it = idx.internalPointer()
            if it is not None and id(it) not in seen and column in (None, idx.column()):
                seen.add(id(it))
                out.append(it)
        return out

    def selectedPlugItems(self):
        return [i for i in self.selectedItems() if i.isPlug and i.alive()]

    def currentItem(self):
        idx = self.currentIndex()
        return idx.internalPointer() if idx.isValid() else None

    def _onRowsInserted(self, parent, first, last):
        model = self.model()
        item = model.itemFromIndex(parent)
        for r in range(first, last + 1):
            if r < len(item.children) and item.children[r].isMore:
                self.setFirstColumnSpanned(r, parent, True)
        if item is model.root:
            # Only addRoots inserts here (rebuilds reset and restore expansion themselves).
            # Deferred: fetching from inside the insert notification would nest inserts.
            new = [c for c in item.children[first : last + 1] if c.isNode]
            QtCore.QTimer.singleShot(0, lambda: self._expandNewRoots(new))
        if not self._valueFitted:
            QtCore.QTimer.singleShot(0, self._fitValueColumn)

    def showEvent(self, event):
        super(VoodooView, self).showEvent(event)
        if not self._valueFitted:
            QtCore.QTimer.singleShot(0, self._fitValueColumn)

    def _fitValueColumn(self):
        """Once: start the value column at its content width; the name column takes the rest."""
        if self._valueFitted or not self.isVisible() or not self.model().rowCount():
            return
        self._valueFitted = True
        self._syncColumns(value=self.sizeHintForColumn(VALUE_COL))

    def _syncColumns(self, name=None, value=None):
        """Size the columns to fill the viewport exactly. Pass the width that should stay put;
        the other column absorbs the difference."""
        if self._syncingColumns:
            return
        total = self.viewport().width()
        lo = self.header().minimumSectionSize()
        if name is None:
            value = self.columnWidth(VALUE_COL) if value is None else value
            value = max(lo, min(value, total - lo))
            name = total - value
        else:
            name = max(lo, min(name, total - lo))
            value = total - name
        self._syncingColumns = True
        try:
            self.setColumnWidth(NAME_COL, max(lo, name))
            self.setColumnWidth(VALUE_COL, max(lo, value))
        finally:
            self._syncingColumns = False

    def _onSectionResized(self, logical, old, new):
        if logical == NAME_COL:  # the divider was dragged
            self._syncColumns(name=new)

    def viewportEvent(self, event):
        result = super(VoodooView, self).viewportEvent(event)
        if event.type() == QEvent.Type.Resize:  # also fires when the scroll bar comes or goes
            self._syncColumns()
        return result

    def drawBranches(self, painter, rect, index):
        # Indentation belongs to the name column: each step takes the colour of the
        # ancestor at that depth, so nested levels read as stripes.
        model = self.model()
        chain = []  # root ... item
        it = index.internalPointer()
        while it is not None and it is not model.root:
            chain.insert(0, it)
            it = it.parent
        painter.fillRect(rect, model.nameBackground(chain[-1]))
        ind = self.indentation()
        for d, anc in enumerate(chain[:-1]):
            painter.fillRect(QtCore.QRect(rect.left() + d * ind, rect.top(), ind, rect.height()), model.nameBackground(anc))
        super(VoodooView, self).drawBranches(painter, rect, index)

    def mousePressEvent(self, event):
        pos = eventPos(event)
        idx = self.indexAt(pos)
        if (
            event.button() == Qt.LeftButton
            and event.modifiers() & Qt.ShiftModifier
            and idx.isValid()
            and self.model().hasChildren(idx)
            and self.visualRect(idx).left() - self.indentation() <= pos.x() < self.visualRect(idx).left()
        ):
            # shift-click on the branch arrow
            if self.isExpanded(idx):
                self.collapseRecursive(idx)
            else:
                self.expandRecursive(idx)
            return
        super(VoodooView, self).mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super(VoodooView, self).mouseReleaseEvent(event)
        if self._autoEditPending:
            self._autoEditPending = False
            QtCore.QTimer.singleShot(0, self._autoEdit)

    def mouseDoubleClickEvent(self, event):
        idx = self.indexAt(eventPos(event))
        item = idx.internalPointer() if idx.isValid() else None
        if item is not None and item.isMore:
            self.model().loadMore(item, everything=bool(event.modifiers() & Qt.ControlModifier))
            return
        if item is not None and self.model().isMatrixEditable(item):
            self.openMatrixEditor(item, self.visualRect(self.model().indexFor(item, VALUE_COL)))
            return
        super(VoodooView, self).mouseDoubleClickEvent(event)

    def openMatrixEditor(self, item, rect):
        precision = int(self.config.get("precision") or 3)
        popup = MatrixEditor(item.path(), max(precision, 3), self)
        popup.destroyed.connect(lambda *_: self.viewport().update())
        popup.adjustSize()
        below = self.viewport().mapToGlobal(rect.bottomLeft())
        screen = QtGui.QGuiApplication.screenAt(below) or QtGui.QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x, y = below.x(), below.y()
        if y + popup.height() > area.bottom():
            y = self.viewport().mapToGlobal(rect.topLeft()).y() - popup.height()  # flip above the cell
        x = max(area.left(), min(x, area.right() - popup.width()))
        y = max(area.top(), min(y, area.bottom() - popup.height()))
        popup.move(x, y)
        popup.show()

    def collapseRecursive(self, index):
        """Collapse `index` and every realized item under it."""
        model = self.model()
        self.setUpdatesEnabled(False)
        try:
            stack = [index]
            while stack:
                idx = stack.pop()
                self.collapse(idx)
                stack.extend(model.indexFor(c) for c in model.itemFromIndex(idx).children if c.children)
        finally:
            self.setUpdatesEnabled(True)

    def expandRecursive(self, index):
        """Expand `index` and everything under it, except nested array attributes (they get huge)."""
        self._expandWhere([index], lambda c: not (c.isPlug and c.kind == "array"))

    def _expandWhere(self, indexes, follow):
        """Expand `indexes`, then recurse into the children that `follow(item)` accepts."""
        model = self.model()
        self.setUpdatesEnabled(False)
        try:
            stack = list(indexes)
            while stack:
                idx = stack.pop()
                if model.canFetchMore(idx):
                    model.fetchMore(idx)  # one batch; a "load more" row stops the rest
                self.expand(idx)
                for c in model.itemFromIndex(idx).children:
                    if c.isMore or not follow(c):
                        continue
                    cidx = model.indexFor(c)
                    if model.hasChildren(cidx):
                        stack.append(cidx)
        finally:
            self.setUpdatesEnabled(True)

    def _expandNewRoots(self, items):
        """Newly loaded roots open with their whole node hierarchy; attributes stay closed."""
        model = self.model()
        live = [model.indexFor(it) for it in items if it.alive() and model._attached(it)]
        self._expandWhere(live, lambda c: c.isNode)

    # ------------------------------------------------------------ expansion

    def saveExpanded(self):
        model = self.model()
        paths = []

        def walk(item, prefix):
            for c in item.children:
                if c.isMore:
                    continue
                if self.isExpanded(model.indexFor(c)):
                    p = prefix + (c.key(),)
                    paths.append(p)
                    walk(c, p)

        walk(model.root, ())
        return paths

    def restoreExpanded(self, paths):
        model = self.model()
        for path in sorted(paths, key=len):
            item = model.root
            for key in path:
                item = model.findChild(item, key)
                if item is None:
                    break
            if item is not None and item is not model.root:
                self.expand(model.indexFor(item))

    # ------------------------------------------------------------ editing

    def commitEdit(self, index, text):
        """Apply an edit to every selected value cell of the edited one's group, when it is selected."""
        item = index.internalPointer()
        model = self.model()
        group = model.editGroup(item)
        items = [i for i in self._editableSelection() if model.editGroup(i) == group]
        if item not in items:
            items = [item]
        errors = model.setPlugValues(items, text)
        for e in errors:
            cmds.warning("VoodooBox: " + e)
        self.viewport().update()
        QtCore.QTimer.singleShot(0, self._autoEdit)  # keep the shared editor up after Enter

    def _editableSelection(self):
        model = self.model()
        return [i for i in self.selectedItems(VALUE_COL) if model.isSettable(i)]

    def sharedEditIndex(self):
        """The value cell to show the shared editor on, or an invalid index when the
        selected settable values are of different groups."""
        items = self._editableSelection()
        model = self.model()
        if not items or len({model.editGroup(i) for i in items}) != 1:
            return QtCore.QModelIndex()
        cur = self.currentIndex()
        if cur.column() == VALUE_COL and cur.internalPointer() in items:
            return cur
        return model.indexFor(items[-1], VALUE_COL)

    def _openEditor(self):
        """(editor, index) of the open value editor, or (None, None)."""
        d = self.itemDelegate()
        p = d.openIndex
        if d.openEditor is None or not shiboken.isValid(d.openEditor) or p is None or not p.isValid():
            return None, None
        return d.openEditor, self.model().index(p.row(), p.column(), p.parent())

    def _autoEdit(self):
        if QtWidgets.QApplication.mouseButtons() & Qt.LeftButton:
            self._autoEditPending = True  # an editor now would end a drag-select; wait for release
            return
        idx = self.sharedEditIndex()
        d = self.itemDelegate()
        editor, open_ = self._openEditor()
        if editor is not None:
            if open_ == idx:
                return
            self.closeEditor(editor, QtWidgets.QAbstractItemDelegate.EndEditHint.NoHint)
        fw = QtWidgets.QApplication.focusWidget()
        if not idx.isValid() or fw is None or not (fw is self or self.isAncestorOf(fw)):
            return  # never pull focus back from the viewport or another panel
        d.autoOpen = True
        try:
            self.edit(idx)
        finally:
            d.autoOpen = False

    def refreshEditor(self):
        """Show the current value in the open editor, unless the user has typed into it."""
        editor, idx = self._openEditor()
        if editor is not None:
            self.itemDelegate().setEditorData(editor, idx)

    # ------------------------------------------------------------ middle drag

    def _dragPressed(self):
        start = self.dragFilter.dragStartPos
        idx = self.indexAt(start) if start is not None else QtCore.QModelIndex()
        item = idx.internalPointer() if idx.isValid() else None
        if item is not None and item.isPlug and item not in self.selectedItems():
            self.setCurrentIndex(idx)
        self._beginDrag()

    def _beginDrag(self):
        items = self.selectedPlugItems()
        cmds.undoInfo(openChunk=True, chunkName="VoodooBox Drag")
        self._dragChunkOpen = True
        self._dragDelta = 0.0
        self.model().beginDrag(items)

    def _dragTick(self, ticks, multiplier):
        if not self._dragChunkOpen:
            return
        self._dragDelta += ticks * multiplier * float(self.config.get("dragStep") or 0.1)
        self.model().updateDrag(self._dragDelta)
        self.viewport().update()
        self.refreshEditor()

    def _dragReleased(self):
        self.closeDrag()

    def closeDrag(self):
        if self._dragChunkOpen:
            self.model().endDrag()
            cmds.undoInfo(closeChunk=True)
            self._dragChunkOpen = False

    def applyDragSettings(self):
        sensitivity = int(self.config.get("dragSensitivity") or 2)
        for f in [self.dragFilter] + self._liveViewportFilters():
            f.dragSensitivity = sensitivity

    # ------------------------------------------------------------ 3D viewport middle drag

    def _liveViewportFilters(self):
        # A filter is parented to its viewport widget, so it dies when Maya rebuilds the panel
        self._viewportFilters = {p: f for p, f in self._viewportFilters.items() if shiboken.isValid(f)}
        return list(self._viewportFilters.values())

    def _onSelectionChanged(self, *_):
        if self.selectedPlugItems():
            self.hookViewports()
        QtCore.QTimer.singleShot(0, self._autoEdit)

    def hookViewports(self):
        """Middle-drag in any 3D viewport drags the selected channels, like the Channel Box.

        shortcut: panels made after the last channel selection aren't hooked until the
        selection changes again; hook on panel creation if that turns out to matter.
        """
        self._liveViewportFilters()
        sensitivity = self.dragFilter.dragSensitivity
        for panel in cmds.getPanel(type="modelPanel") or []:
            try:
                ptr = int(omui.M3dView.getM3dViewFromModelPanel(panel).widget())
            except (RuntimeError, TypeError):
                continue
            if not ptr or ptr in self._viewportFilters:
                continue
            widget = shiboken.wrapInstance(ptr, QtWidgets.QWidget)
            f = ViewportDragFilter(widget, self._canViewportDrag)
            f.dragSensitivity = sensitivity
            f.dragPressed.connect(self._beginDrag)
            f.dragTick.connect(self._dragTick)
            f.dragReleased.connect(self._dragReleased)
            widget.installEventFilter(f)
            self._viewportFilters[ptr] = f

    def unhookViewports(self):
        for f in self._liveViewportFilters():
            f.parent().removeEventFilter(f)
            f.deleteLater()
        self._viewportFilters = {}

    def _canViewportDrag(self, event):
        # Alt+middle is Maya's camera pan; a hidden VoodooBox shouldn't steal the mouse
        if event.modifiers() & Qt.AltModifier or not self.isVisible():
            return False
        return any(i.kind in DRAG_KINDS for i in self.selectedPlugItems())
