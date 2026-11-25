"""Painting and editors for VoodooBox rows."""

from . import mayaUtils as mu
from .model import VALUE_COL, MayaSelectedRole, StateRole
from .qt import QtCore, QtGui, QtWidgets, Qt

QStyle = QtWidgets.QStyle
VALUE_INDENT = 6  # px the value text sits right of the column edge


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

    def model(self):
        return self.view.model()

    def paint(self, painter, option, index):
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        model = self.model()
        cell = QtCore.QRect(opt.rect)

        treeSel = bool(opt.state & QStyle.StateFlag.State_Selected)
        mayaSel = bool(index.data(MayaSelectedRole))
        state = index.data(StateRole) if index.column() == VALUE_COL else None

        bg = fg = None
        if state:
            bg = model.qcolor(state)
            fg = model.qcolor("lockedText" if state == "locked" else "stateText")
        elif treeSel and mayaSel:
            bg = model.qcolor("selectedBoth")
        elif treeSel:
            bg = model.qcolor("selectedTree")
        elif mayaSel:
            bg = model.qcolor("selectedMaya")
        elif index.column() != VALUE_COL:
            bg = model.qcolor("nameColumn")

        opt.state &= ~QStyle.StateFlag.State_Selected
        if bg is not None:
            opt.backgroundBrush = QtGui.QBrush(bg)
        if index.column() == VALUE_COL:
            # Fill the whole cell, then shift only the text right.
            if bg is not None:
                painter.fillRect(cell, bg)
            opt.rect.adjust(VALUE_INDENT, 0, 0, 0)
        if fg is not None:
            opt.palette.setColor(QtGui.QPalette.ColorRole.Text, fg)

        style = opt.widget.style() if opt.widget is not None else QtWidgets.QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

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
            combo = QtWidgets.QComboBox(parent)
            if item.kind == "bool":
                combo.addItem("off", False)
                combo.addItem("on", True)
            else:
                for value, name in mu.enumFields(item.plug.attribute()):
                    combo.addItem(name, value)
            combo.activated.connect(lambda *_: self._commitAndClose(combo))
            return combo
        editor = QtWidgets.QLineEdit(parent)
        editor.setFrame(False)
        editor.setTextMargins(VALUE_INDENT, 0, 0, 0)
        return editor

    def _commitAndClose(self, editor):
        self.commitData.emit(editor)
        self.closeEditor.emit(editor, QtWidgets.QAbstractItemDelegate.EndEditHint.NoHint)

    def setEditorData(self, editor, index):
        text = index.data(Qt.EditRole) or ""
        if isinstance(editor, QtWidgets.QComboBox):
            i = editor.findText(text)
            editor.setCurrentIndex(max(i, 0))
            QtCore.QTimer.singleShot(0, editor.showPopup)
        else:
            editor.setText(text)
            editor.selectAll()

    def setModelData(self, editor, model, index):
        if isinstance(editor, QtWidgets.QComboBox):
            text = editor.currentText()
        else:
            text = editor.text()
        if text.strip() or index.internalPointer().kind == "string":
            self.view.commitEdit(index, text)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)
