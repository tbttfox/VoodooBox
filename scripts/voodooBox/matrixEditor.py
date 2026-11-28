"""Popup editor for an unconnected matrix plug, like the Attribute Editor's matrix widget."""

import maya.api.OpenMaya as om
from maya import cmds

from . import mayaUtils as mu
from .qt import QtWidgets, Qt

_IDENTITY = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]
_ROWS = ("Translate", "Rotate", "Scale", "Shear")
_SPACE = om.MSpace.kTransform


def _field(decimals):
    f = QtWidgets.QDoubleSpinBox()
    f.setRange(-1e9, 1e9)
    f.setDecimals(decimals)
    f.setButtonSymbols(QtWidgets.QAbstractSpinBox.ButtonSymbols.NoButtons)
    f.setKeyboardTracking(False)  # valueChanged on Enter / focus out, not every keystroke
    return f


class MatrixEditor(QtWidgets.QFrame):
    """Composition and Matrix tabs. Every change is one undoable setAttr."""

    def __init__(self, path, decimals, parent=None):
        super(MatrixEditor, self).__init__(parent, Qt.Popup)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setFrameShape(QtWidgets.QFrame.Shape.StyledPanel)
        self.path = path

        comp = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(comp)
        self._compFields = []
        for r, name in enumerate(_ROWS):
            grid.addWidget(QtWidgets.QLabel(name), r, 0)
            row = []
            for c in range(3):
                f = _field(decimals)
                f.valueChanged.connect(lambda v, r=r, c=c: self._setComponent(r, c, v))
                grid.addWidget(f, r, c + 1)
                row.append(f)
            self._compFields.append(row)

        mat = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(mat)
        self._matFields = []
        for i in range(16):
            f = _field(decimals)
            f.valueChanged.connect(lambda v, i=i: self._setElement(i, v))
            grid.addWidget(f, i // 4, i % 4)
            self._matFields.append(f)

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(comp, "Composition")
        tabs.addTab(mat, "Matrix")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(tabs)
        self._load()

    # Exact values live here; the spin boxes round to their decimals, so never read back from them.
    def _load(self, keepComposition=False):
        self._m = list(mu.readMatrix(self.path) or _IDENTITY)
        if not keepComposition:
            tm = om.MTransformationMatrix(om.MMatrix(self._m))
            dist, ang = om.MDistance.uiUnit(), om.MAngle.uiUnit()
            t, r = tm.translation(_SPACE), tm.rotation()
            self._comp = [
                [om.MDistance(v).asUnits(dist) for v in (t.x, t.y, t.z)],
                [om.MAngle(v).asUnits(ang) for v in (r.x, r.y, r.z)],
                list(tm.scale(_SPACE)),
                list(tm.shear(_SPACE)),
            ]
        for fields, values in zip(self._compFields + [self._matFields], self._comp + [self._m]):
            for f, v in zip(fields, values):
                f.blockSignals(True)
                f.setValue(v)
                f.blockSignals(False)

    def _setComponent(self, r, c, value):
        self._comp[r][c] = value
        t, rot, s, sh = self._comp
        dist, ang = om.MDistance.uiUnit(), om.MAngle.uiUnit()
        tm = om.MTransformationMatrix()
        tm.setTranslation(om.MVector(*[om.MDistance(v, dist).asCentimeters() for v in t]), _SPACE)
        tm.setRotation(om.MEulerRotation(*[om.MAngle(v, ang).asRadians() for v in rot]))
        tm.setScale(s, _SPACE)
        tm.setShear(sh, _SPACE)
        m = tm.asMatrix()
        # Keep the typed composition: decomposing again could flip e.g. 190 degrees to -170
        self._apply([m.getElement(i // 4, i % 4) for i in range(16)], keepComposition=True)

    def _setElement(self, i, value):
        m = list(self._m)
        m[i] = value
        self._apply(m)

    def _apply(self, values, keepComposition=False):
        try:
            cmds.setAttr(self.path, *values, type="matrix")
        except RuntimeError as e:
            cmds.warning("VoodooBox: %s" % e)
            keepComposition = False
        self._load(keepComposition)
