"""Tree view for VoodooBox: Channel Box style editing and middle-drag."""

from maya import cmds

from .delegate import VoodooDelegate
from .dragFilter import DragFilter
from .model import NAME_COL, VALUE_COL
from .qt import QtCore, QtGui, QtWidgets, Qt, eventPos


class VoodooView(QtWidgets.QTreeView):
    def __init__(self, model, config, parent=None):
        super(VoodooView, self).__init__(parent)
        self.config = config
        self.setModel(model)
        self.setItemDelegate(VoodooDelegate(self))
        self.setUniformRowHeights(True)
        self.setIndentation(12)
        self.setAllColumnsShowFocus(True)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(
            QtWidgets.QAbstractItemView.EditTrigger.DoubleClicked
            | QtWidgets.QAbstractItemView.EditTrigger.SelectedClicked
            | QtWidgets.QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.header().setStretchLastSection(True)
        self.header().setMinimumSectionSize(40)
        self._valueFitted = False
        self.setColumnWidth(NAME_COL, 170)

        # The delegate paints selection itself; keep the branch area neutral too.
        pal = self.palette()
        pal.setColor(QtGui.QPalette.ColorRole.Highlight, QtGui.QColor(0, 0, 0, 0))
        pal.setColor(QtGui.QPalette.ColorRole.HighlightedText, pal.color(QtGui.QPalette.ColorRole.Text))
        self.setPalette(pal)

        model.rowsInserted.connect(self._onRowsInserted)

        self.dragFilter = DragFilter(self.viewport())
        self.dragFilter.dragSensitivity = int(config.get("dragSensitivity") or 2)
        self.viewport().installEventFilter(self.dragFilter)
        self.dragFilter.dragPressed.connect(self._dragPressed)
        self.dragFilter.dragTick.connect(self._dragTick)
        self.dragFilter.dragReleased.connect(self._dragReleased)
        self._dragDelta = 0.0
        self._dragChunkOpen = False

    # ------------------------------------------------------------ items

    def selectedItems(self):
        out, seen = [], set()
        for idx in self.selectionModel().selectedRows(NAME_COL):
            it = idx.internalPointer()
            if it is not None and id(it) not in seen:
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
        if not self._valueFitted:
            QtCore.QTimer.singleShot(0, self._fitValueColumn)

    def showEvent(self, event):
        super(VoodooView, self).showEvent(event)
        if not self._valueFitted:
            QtCore.QTimer.singleShot(0, self._fitValueColumn)

    def _fitValueColumn(self):
        """Once: start the stretching value column at its content width; the name column takes the rest."""
        if self._valueFitted or not self.isVisible() or not self.model().rowCount():
            return
        self._valueFitted = True
        rest = self.viewport().width() - self.sizeHintForColumn(VALUE_COL)
        self.setColumnWidth(NAME_COL, max(self.columnWidth(NAME_COL), rest))

    def drawBranches(self, painter, rect, index):
        # Indentation belongs to the name column, so give it the same background.
        painter.fillRect(rect, self.model().qcolor("nameColumn"))
        super(VoodooView, self).drawBranches(painter, rect, index)

    def mouseDoubleClickEvent(self, event):
        idx = self.indexAt(eventPos(event))
        item = idx.internalPointer() if idx.isValid() else None
        if item is not None and item.isMore:
            self.model().loadMore(item, everything=bool(event.modifiers() & Qt.ControlModifier))
            return
        super(VoodooView, self).mouseDoubleClickEvent(event)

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
        """Apply an edit to every selected channel when the edited one is selected."""
        item = index.internalPointer()
        items = self.selectedPlugItems()
        if item not in items:
            items = [item]
        errors = self.model().setPlugValues(items, text)
        for e in errors:
            cmds.warning("VoodooBox: " + e)
        self.viewport().update()

    # ------------------------------------------------------------ middle drag

    def _dragPressed(self):
        start = self.dragFilter.dragStartPos
        idx = self.indexAt(start) if start is not None else QtCore.QModelIndex()
        item = idx.internalPointer() if idx.isValid() else None
        if item is not None and item.isPlug and item not in self.selectedItems():
            self.setCurrentIndex(idx)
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

    def _dragReleased(self):
        self.closeDrag()

    def closeDrag(self):
        if self._dragChunkOpen:
            self.model().endDrag()
            cmds.undoInfo(closeChunk=True)
            self._dragChunkOpen = False
