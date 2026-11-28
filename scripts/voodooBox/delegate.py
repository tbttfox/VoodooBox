"""Painting and editors for VoodooBox rows."""

from . import mayaUtils as mu
from .model import VALUE_COL
from .qt import QtCore, QtGui, QtWidgets, Qt

QStyle = QtWidgets.QStyle
VALUE_INDENT = 6  # px the value text sits right of the column edge

# Looked up once: enum attribute access is slow in PySide6, and paint runs per cell
_SELECTED = QStyle.StateFlag.State_Selected
_HAS_FOCUS = QStyle.StateFlag.State_HasFocus
_CLEAR_SEL_FOCUS = ~(_SELECTED | _HAS_FOCUS)
_HAS_DISPLAY = QtWidgets.QStyleOptionViewItem.ViewItemFeature.HasDisplay
_HAS_DECORATION = QtWidgets.QStyleOptionViewItem.ViewItemFeature.HasDecoration
_ALIGN_RIGHT = Qt.AlignRight | Qt.AlignVCenter
_TEXT_ROLE = QtGui.QPalette.ColorRole.Text


class VoodooDelegate(QtWidgets.QStyledItemDelegate):
    """Paints the three selection states and the Channel Box state colours.

    The name column shows selection: tree only, Maya only, or both. The value
    column shows the channel state colour (keyed, connected, locked, ...) and
    falls back to the selection colour. A selected coloured cell gets an outline
    so the selection stays visible.
    """

    def __init__(self, view):
        super(VoodooDelegate, self).__init__(view)
        self.view = view
        self.autoOpen = False  # the view is opening the shared editor itself: no combo popup
        self.openEditor = self.openIndex = None
        self._bold = None  # (font, metrics), made from the view font on first use

    def model(self):
        return self.view.model()

    def resetFonts(self):
        self._bold = None

    def paint(self, painter, option, index):
        item = index.internalPointer()
        if item is None:
            return
        sel = bool(option.state & _SELECTED)
        focus = bool(option.state & _HAS_FOCUS)
        self.paintCell(painter, option, QtCore.QRect(option.rect), item, index.column(), sel, focus)

    def paintCell(self, painter, option, cell, item, col, treeSel, focus):
        """Paint one cell. The view's drawRow calls this directly with its own selection
        lookup, so painting never goes through QItemSelectionModel.isSelected."""
        model = self.model()
        text, fg, bold, icon, alignRight, state = model.cell(item, col)
        mayaSel = item.isNode and item.hash in model.mayaSelected

        if state:
            bgName = state
            fg = model.qcolor("lockedText" if state == "locked" else "stateText")
        elif treeSel and mayaSel:
            bgName = "selectedBoth"
        elif treeSel:
            bgName = "selectedTree"
        elif mayaSel:
            bgName = "selectedMaya"
        else:
            bgName = None

        opt = QtWidgets.QStyleOptionViewItem(option)
        opt.rect = cell
        state_ = option.state & _CLEAR_SEL_FOCUS
        opt.state = state_ | _HAS_FOCUS if focus else state_
        opt.features = _HAS_DISPLAY | _HAS_DECORATION if icon is not None else _HAS_DISPLAY
        opt.text = text
        if icon is not None:
            opt.icon = icon
        if bold:
            if self._bold is None:
                f = QtGui.QFont(self.view.font())
                f.setBold(True)
                self._bold = (f, QtGui.QFontMetrics(f))
            opt.font, opt.fontMetrics = self._bold
        if alignRight:
            opt.displayAlignment = _ALIGN_RIGHT
        if fg is not None:
            opt.palette.setColor(_TEXT_ROLE, fg)

        if bgName is not None:
            brush = model.qbrush(bgName)
        elif col != VALUE_COL:
            brush = QtGui.QBrush(model.nameBackground(item))
        else:
            brush = None
        if brush is not None:
            if col == VALUE_COL:
                painter.fillRect(cell, brush)  # fill the whole cell, then shift only the text right
            else:
                opt.backgroundBrush = brush
        if col == VALUE_COL:
            opt.rect = cell.adjusted(VALUE_INDENT, 0, 0, 0)

        widget = option.widget
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        if state and (treeSel or mayaSel):
            name = "selectedBoth" if (treeSel and mayaSel) else ("selectedTree" if treeSel else "selectedMaya")
            painter.save()
            pen = QtGui.QPen(model.qcolor(name))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawRect(cell.adjusted(1, 1, -1, -1))
            painter.restore()

    def sizeHint(self, option, index):
        s = super(VoodooDelegate, self).sizeHint(option, index)
        s.setHeight(max(18, min(s.height(), 20)))
        if index.column() == VALUE_COL:
            s.setWidth(s.width() + VALUE_INDENT)
        return s

    # ------------------------------------------------------------ editors

    def createEditor(self, parent, option, index):
        item = index.internalPointer()
        if item is None or not item.isPlug:
            return None
        if item.kind in ("bool", "enum"):
            editor = QtWidgets.QComboBox(parent)
            if item.kind == "bool":
                editor.addItem("off", False)
                editor.addItem("on", True)
            else:
                for value, name in mu.enumFields(item.plug.attribute()):
                    editor.addItem(name, value)
            editor.activated.connect(lambda *_: self._pickAndClose(editor))
        else:
            editor = QtWidgets.QLineEdit(parent)
            editor.setFrame(False)
            editor.setTextMargins(VALUE_INDENT, 0, 0, 0)
        editor.installEventFilter(self.view.editorForwarder)
        self.openEditor, self.openIndex = editor, QtCore.QPersistentModelIndex(index)
        return editor

    def destroyEditor(self, editor, index):
        if editor is self.openEditor:
            self.openEditor = self.openIndex = None
        super(VoodooDelegate, self).destroyEditor(editor, index)

    def _pickAndClose(self, editor):
        editor.setProperty("picked", True)
        self.commitData.emit(editor)
        self.closeEditor.emit(editor, QtWidgets.QAbstractItemDelegate.EndEditHint.NoHint)

    def setEditorData(self, editor, index):
        """Also called to refresh an open editor, so never overwrite what the user has typed."""
        text = index.data(Qt.EditRole) or ""
        opening = not editor.property("opened")
        editor.setProperty("opened", True)
        if isinstance(editor, QtWidgets.QComboBox):
            editor.setCurrentIndex(max(editor.findText(text), 0))
            if opening and not self.autoOpen:
                QtCore.QTimer.singleShot(0, editor.showPopup)
        elif not editor.isModified():
            editor.setText(text)
            editor.selectAll()

    def setModelData(self, editor, model, index):
        # Only real edits: a shared editor losing focus must not copy its value onto the selection
        if isinstance(editor, QtWidgets.QComboBox):
            if not editor.property("picked"):
                return
            text = editor.currentText()
        else:
            if not editor.isModified():
                return
            text = editor.text()
        if text.strip() or index.internalPointer().kind == "string":
            self.view.commitEdit(index, text)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)
