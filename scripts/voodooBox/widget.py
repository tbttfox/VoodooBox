"""The VoodooBox panel: toolbar, tree, Maya callbacks and docking."""

import os

import maya.api.OpenMaya as om
from maya import cmds

from . import mayaUtils as mu
from . import menus
from .config import CONNECTIONS_FILE, VISIBILITY_FILE, Config
from .model import VoodooModel
from .qt import QKeySequence, QShortcut, QtCore, QtGui, QtWidgets, Qt
from .view import VoodooView

MayaQWidgetDockableMixin = None
if om.MGlobal.mayaState() == om.MGlobal.kInteractive:
    # The mixin needs Maya's main window, so only dock in the interactive GUI
    try:
        from maya.app.general.mayaMixin import MayaQWidgetDockableMixin
    except ImportError:
        pass
_BASES = (MayaQWidgetDockableMixin, QtWidgets.QWidget) if MayaQWidgetDockableMixin else (QtWidgets.QWidget,)

_STRUCTURE_MSGS = (
    om.MNodeMessage.kConnectionMade
    | om.MNodeMessage.kConnectionBroken
    | om.MNodeMessage.kAttributeArrayAdded
    | om.MNodeMessage.kAttributeArrayRemoved
    | om.MNodeMessage.kAttributeAdded
    | om.MNodeMessage.kAttributeRemoved
)


class CallbackManager(object):
    """Owns every Maya callback id so they can all be removed in one place.

    It is a plain object (not a QObject) so it can still clean up after the
    widget's C++ side has been deleted.
    """

    def __init__(self):
        self.globalIds = []
        self.nodeIds = {}  # hash -> [ids]

    def add(self, cbid):
        self.globalIds.append(cbid)

    def setNode(self, h, ids):
        self.nodeIds[h] = ids

    def removeNode(self, h):
        _remove(self.nodeIds.pop(h, []))

    def removeAll(self):
        _remove(self.globalIds)
        self.globalIds = []
        for ids in self.nodeIds.values():
            _remove(ids)
        self.nodeIds = {}


def _remove(ids):
    for i in ids:
        try:
            om.MMessage.removeCallback(i)
        except (RuntimeError, ValueError):
            pass


class VoodooBoxWidget(*_BASES):
    OBJECT_NAME = "VoodooBox"

    def __init__(self, parent=None):
        super(VoodooBoxWidget, self).__init__(parent=parent)
        self.setObjectName(self.OBJECT_NAME)
        self.setWindowTitle("VoodooBox")
        self.setAttribute(Qt.WA_DeleteOnClose, True)

        self.config = Config()
        self.model = VoodooModel(self.config, self)
        self.view = VoodooView(self.model, self.config, self)
        self._cleaned = False
        self._ownSelection = None
        self._shortcut = None

        self._pendSelection = False
        self._pendRepaint = False  # values, names or states may have changed
        self._pendPrune = False
        self._pendResync = set()
        self._pendWatch = False
        self._scheduled = False  # mirrors _timer.isActive() without a Qt call per callback
        self._channelBoxPaths = None
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(15)
        self._timer.timeout.connect(self._processPending)

        self._buildUi()
        self._installShortcut()

        self.view.customContextMenuRequested.connect(self._showMenu)
        self.view.selectionModel().selectionChanged.connect(self._onTreeSelectionChanged)
        self.model.rowsInserted.connect(self._watchLater)
        self.model.rowsRemoved.connect(self._watchLater)
        self.model.modelReset.connect(self._watchLater)

        self._callbacks = CallbackManager()
        cbs = self._callbacks
        self.destroyed.connect(lambda *_: cbs.removeAll())
        self._registerCallbacks()

        self._handleSelection(force=True)

    # ------------------------------------------------------------ UI

    def _toggle(self, bar, text, tip, key, slot):
        a = bar.addAction(text)
        a.setToolTip(tip)
        a.setCheckable(True)
        a.setChecked(bool(self.config.get(key)))
        a.toggled.connect(slot)
        return a

    def _buildUi(self):
        bar = QtWidgets.QToolBar(self)
        bar.setIconSize(QtCore.QSize(16, 16))
        bar.setToolButtonStyle(Qt.ToolButtonTextOnly)
        bar.setStyleSheet("QToolButton { padding: 1px 4px; }")

        def act(text, tip, slot):
            a = bar.addAction(text)
            a.setToolTip(tip)
            a.triggered.connect(lambda *_: slot())
            return a

        act("Load", "Replace the tree with the Maya selection", self.loadSelection)
        act("Add", "Append the Maya selection to the tree", self.addSelection)
        act("Remove", "Remove the selected root items (or the roots of selected items)", self.removeSelected)
        act("Clear", "Clear the tree", self.model.clear)
        bar.addSeparator()
        self.autoAction = self._toggle(
            bar, "Auto", "Auto-update: replace the tree when the Maya selection changes", "autoUpdate", self._setAuto
        )
        self.syncAction = self._toggle(
            bar, "Sync", "Selecting items in the tree selects their nodes in Maya", "syncSelection", self._setSync
        )
        bar.addSeparator()
        self.allAction = self._toggle(
            bar, "All", "Show all attributes, not only the node type defaults", "showAll", self._setShowAll
        )
        self.srcAction = self._toggle(
            bar, "Src", "Show connection sources instead of values on connected channels", "showSources", self._setShowSources
        )
        bar.addSeparator()
        act("Collapse", "Collapse every item", self.view.collapseAll)
        act("Refresh", "Rebuild the tree from the scene", self.refresh)

        tools = QtWidgets.QToolButton(self)
        tools.setText("☰")
        tools.setToolTip("Settings and configuration files")
        tools.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        tm = QtWidgets.QMenu(tools)
        tm.addAction("Settings...").triggered.connect(lambda *_: self.openSettings())
        tm.addSeparator()
        tm.addAction("Open Config Folder").triggered.connect(lambda *_: self._openPath(self.config.dir))
        tm.addAction("Edit Attribute Visibility JSON").triggered.connect(
            lambda *_: self._openPath(self.config.path(VISIBILITY_FILE))
        )
        tm.addAction("Edit Default Connections JSON").triggered.connect(
            lambda *_: self._openPath(self.config.path(CONNECTIONS_FILE))
        )
        tm.addAction("Reload Config Files").triggered.connect(lambda *_: self.reloadConfig())
        tools.setMenu(tm)
        bar.addWidget(tools)

        self.filterEdit = QtWidgets.QLineEdit(self)
        self.filterEdit.setPlaceholderText("Filter attributes...")
        self.filterEdit.setClearButtonEnabled(True)
        self._filterTimer = QtCore.QTimer(self)
        self._filterTimer.setSingleShot(True)
        self._filterTimer.setInterval(250)
        self._filterTimer.timeout.connect(self._applyFilter)
        self.filterEdit.textChanged.connect(lambda *_: self._filterTimer.start())

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        lay.addWidget(bar)
        lay.addWidget(self.filterEdit)
        lay.addWidget(self.view)

    def _openPath(self, path):
        if not os.path.exists(path):
            cmds.warning("VoodooBox: %s does not exist yet" % path)
            return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

    def _showMenu(self, pos):
        idx = self.view.indexAt(pos)
        clicked = idx.internalPointer() if idx.isValid() else None
        if clicked is not None and clicked not in self.view.selectedItems() and not clicked.isMore:
            self.view.setCurrentIndex(idx)
        menu = menus.buildMenu(self, clicked)
        menu.exec_(self.view.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------ settings

    def setSetting(self, key, value, rebuild=False, *_):
        self.config.set(key, value)
        if rebuild:
            self._rebuildKeepingState()
        else:
            self.model.invalidate()
            self.view.viewport().update()

    def openSettings(self):
        dlg = SettingsDialog(self.config, self)
        if dlg.exec_():
            dlg.apply()
            self.model.resetColors()
            self.view.applyDragSettings()
            self._installShortcut()
            self._rebuildKeepingState()

    def reloadConfig(self):
        self.config.reload()
        self.model.resetColors()
        self._installShortcut()
        self._rebuildKeepingState()

    def _installShortcut(self):
        if self._shortcut is not None:
            self._shortcut.setEnabled(False)
            self._shortcut.setParent(None)
            self._shortcut.deleteLater()
            self._shortcut = None
        seq = self.config.get("quickConnectHotkey")
        if seq:
            # Application-wide, so it works while the cursor is over the viewport
            self._shortcut = QShortcut(QKeySequence(seq), self)
            self._shortcut.setContext(Qt.ApplicationShortcut)
            self._shortcut.activated.connect(self.quickConnect)

    # ------------------------------------------------------------ toggles

    def _setAuto(self, on):
        self.config.set("autoUpdate", bool(on))
        if on:
            self._handleSelection(force=True)

    def _setSync(self, on):
        self.config.set("syncSelection", bool(on))
        if on:
            self._onTreeSelectionChanged()

    def _setShowAll(self, on):
        self.config.set("showAll", bool(on))
        self.model.showAll = bool(on)
        self._rebuildKeepingState()

    def _setShowSources(self, on):
        self.config.set("showSources", bool(on))
        self.model.showSources = bool(on)
        self.model.invalidate()
        self.view.viewport().update()

    def _applyFilter(self):
        self.model.filterText = self.filterEdit.text()
        self._rebuildKeepingState()
        if self.model.filterText.strip():
            # expand roots so matches are visible
            for r in self.model.rootItems():
                self.view.expand(self.model.indexFor(r))

    def _rebuildKeepingState(self):
        paths = self.view.saveExpanded()
        self.model.rebuildAll()
        self.view.restoreExpanded(paths)

    # ------------------------------------------------------------ tree contents

    def loadSelection(self):
        self.model.setRoots(mu.selectedNodes())

    def addSelection(self):
        self.model.addRoots(mu.selectedNodes())

    def removeSelected(self):
        roots = set()
        for it in self.view.selectedItems():
            while it.parent is not None and it.parent is not self.model.root:
                it = it.parent
            if it.parent is self.model.root:
                roots.add(it)
        self.model.removeRoots(roots)

    def refresh(self):
        self.model.pruneDead()
        self._rebuildKeepingState()
        self._handleSelection(force=False)

    # ------------------------------------------------------------ selection

    def _handleSelection(self, force=False):
        nodes = mu.selectedNodes()
        hashes = [mu.handleHash(n) for n in nodes]
        changed = self.model.setMayaSelected(hashes)
        own = self._ownSelection is not None and set(hashes) == self._ownSelection
        self._ownSelection = None
        if self.config.get("autoUpdate") and (force or not own):
            current = [r.hash for r in self.model.rootItems()]
            if current != hashes:
                self.model.setRoots(nodes)
        if changed:
            self.view.viewport().update()

    def _onTreeSelectionChanged(self, *_):
        # Qt repaints the cells whose selection changed; no full repaint needed here
        if not self.config.get("syncSelection"):
            return
        nodes, hashes, plugPaths = [], set(), []
        for it in self.view.selectedItems():
            if it.isMore or not it.alive():
                continue
            h = it.handle.hashCode()
            if h not in hashes:
                hashes.add(h)
                nodes.append(mu.nodePath(it.handle.object()))
            if it.isPlug:
                plugPaths.append(it.path())
        # cmds.select refreshes the Attribute Editor, Channel Box and Outliner: skip it
        # when Maya already has exactly these nodes (e.g. more channels on the same node)
        if hashes != self.model.mayaSelected or self._pendSelection:
            self._ownSelection = hashes
            if nodes:
                cmds.select(nodes, replace=True, noExpand=True)
            else:
                cmds.select(clear=True)
        if plugPaths:
            if self._channelBoxPaths is None:
                QtCore.QTimer.singleShot(0, self._flushChannelBox)
            self._channelBoxPaths = plugPaths  # only the latest selection is applied

    def _flushChannelBox(self):
        paths, self._channelBoxPaths = self._channelBoxPaths, None
        if paths and not self._cleaned:
            _selectInChannelBox(paths)

    # ------------------------------------------------------------ quick connect

    def quickConnect(self):
        """Connect each selected Maya object's default plug into the highlighted channel."""
        item = self.view.currentItem()
        if item is None or not item.isPlug:
            plugs = self.view.selectedPlugItems()
            item = plugs[0] if plugs else None
        if item is None or not item.alive():
            cmds.warning("VoodooBox: highlight an input channel in VoodooBox first")
            return
        owner = self.model.ownerNode(item)
        rule, targets, childAttr = _quickConnectTarget(self.config, owner.typeName, item)
        if rule is None:
            cmds.warning(
                "VoodooBox: no default connection for %s.%s; add one to %s"
                % (owner.typeName, item.attrName, self.config.path(CONNECTIONS_FILE))
            )
            return
        targetHash = owner.hash
        sources = []
        for obj in mu.selectedNodes():
            if mu.handleHash(obj) == targetHash:
                continue
            src = mu.ruleSourcePath(self.config, obj, rule)
            if src is None:
                cmds.warning("VoodooBox: %s has no %s plug for this rule" % (mu.nodeName(obj), rule.get("defaultPlug")))
            else:
                sources.append(src)
        if not sources:
            cmds.warning("VoodooBox: select the object(s) to connect in Maya")
            return
        dsts = targets(len(sources))
        try:
            with mu.undoChunk("VoodooBox Quick Connect"):
                for src, dst in zip(sources, dsts):
                    cmds.connectAttr(src, dst, force=True)
        except RuntimeError as e:
            cmds.warning("VoodooBox: quick connect failed: %s" % str(e).strip())
            return
        om.MGlobal.displayInfo("VoodooBox: connected %s" % ", ".join("%s -> %s" % p for p in zip(sources, dsts)))

    def saveConnectionRule(self, item):
        src = mu.realSource(item.plug)
        if src is None:
            return
        owner = self.model.ownerNode(item)
        srcAttr = mu.attrChain(src)[0]
        srcType = mu.typeName(src.node())
        self.config.addConnectionRule(owner.typeName, item.attrName, srcType, srcAttr)
        om.MGlobal.displayInfo(
            "VoodooBox: %s.%s now defaults to %s.%s" % (owner.typeName, item.attrName, srcType, srcAttr)
        )
        self.model.invalidate()
        self.view.viewport().update()

    def setDefaultVisible(self, items, visible):
        """Add or remove attributes from the node type's default list."""
        byType = {}
        for it in items:
            owner = self.model.ownerNode(it)
            byType.setdefault(owner.typeName, (owner, []))[1].append(it)
        for nodeType, (owner, its) in byType.items():
            names = set(self.config.visibleAttrs(nodeType, owner.handle.object()))
            fn = om.MFnDependencyNode(owner.handle.object())
            for it in its:
                chain = mu.attrChain(it.plug)
                if visible:
                    names.add(chain[0])
                else:
                    _hideInList(fn, names, chain)
            self.config.setVisibleAttrs(nodeType, names)
        self._rebuildKeepingState()

    # ------------------------------------------------------------ callbacks

    def _registerCallbacks(self):
        cbs = self._callbacks
        add = cbs.add
        add(om.MEventMessage.addEventCallback("SelectionChanged", self._cbSelection))
        for ev in ("timeChanged", "Undo", "Redo"):
            add(om.MEventMessage.addEventCallback(ev, self._cbRepaint))
        for msg in (om.MSceneMessage.kBeforeNew, om.MSceneMessage.kBeforeOpen):
            add(om.MSceneMessage.addCallback(msg, self._cbSceneReset))
        for msg in (om.MSceneMessage.kAfterRemoveReference, om.MSceneMessage.kAfterUnloadReference):
            add(om.MSceneMessage.addCallback(msg, self._cbPrune))
        add(om.MDGMessage.addNodeRemovedCallback(self._cbNodeRemoved, "dependNode"))
        add(om.MNodeMessage.addNameChangedCallback(om.MObject.kNullObj, self._cbRepaint))

    def _schedule(self):
        if not self._scheduled and not self._cleaned:
            self._scheduled = True
            self._timer.start()

    def _cbSelection(self, *_):
        self._pendSelection = True
        self._schedule()

    def _cbRepaint(self, *_):
        # Node dirty callbacks land here from inside Maya's evaluation, once per dirty
        # plug on every watched node: keep this to two attribute reads
        self._pendRepaint = True
        if not self._scheduled:
            self._schedule()

    def _cbPrune(self, *_):
        self._pendPrune = True
        self._schedule()

    def _cbNodeRemoved(self, *_):
        # The node is still valid during this callback; check once it's gone
        self._pendPrune = True
        self._schedule()

    def _cbSceneReset(self, *_):
        # MObjects die with the scene: drop everything now, not later
        self.view.closeDrag()
        for h in list(self._callbacks.nodeIds):
            self._callbacks.removeNode(h)
        self.model.clear()

    def _cbAttrChanged(self, msg, plug, *_):
        if msg & _STRUCTURE_MSGS:
            try:
                self._pendResync.add(mu.handleHash(plug.node()))
            except RuntimeError:
                pass
        self._pendRepaint = True
        self._schedule()

    def _watchLater(self, *_):
        self._pendWatch = True
        self._schedule()

    def _syncWatched(self):
        """Per-node callbacks for exactly the nodes that have items in the tree."""
        cbs = self._callbacks
        watched = self.model.watchedNodes()
        for h in [h for h in cbs.nodeIds if h not in watched]:
            cbs.removeNode(h)
        for h, handle in watched.items():
            if h in cbs.nodeIds:
                continue
            obj = handle.object()
            try:
                cbs.setNode(
                    h,
                    [
                        om.MNodeMessage.addAttributeChangedCallback(obj, self._cbAttrChanged),
                        om.MNodeMessage.addNodeDirtyCallback(obj, self._cbRepaint),
                    ],
                )
            except RuntimeError:
                pass

    def _processPending(self):
        self._scheduled = False
        if self._cleaned:
            return
        prune, resync, repaint = self._pendPrune, self._pendResync, self._pendRepaint
        self._pendPrune, self._pendResync, self._pendRepaint = False, set(), False
        repaint = repaint or prune or bool(resync)
        if repaint:
            self.model.invalidate()
        if prune or resync:
            paths = self.view.saveExpanded()
            if prune:
                self.model.pruneDead()
            if resync:
                self.model.resyncNodes(resync)
            self.view.restoreExpanded(paths)
            self._pendWatch = True
        if self._pendSelection:
            self._pendSelection = False
            self._handleSelection()
        if self._pendWatch:
            self._pendWatch = False
            self._syncWatched()
        if repaint:
            self.view.viewport().update()
            self.view.refreshEditor()

    # ------------------------------------------------------------ teardown

    def cleanup(self):
        if self._cleaned:
            return
        self._cleaned = True
        self._timer.stop()
        self.view.closeDrag()
        self.view.unhookViewports()
        self._callbacks.removeAll()
        if self._shortcut is not None:
            self._shortcut.setEnabled(False)

    def closeEvent(self, event):
        self.cleanup()
        super(VoodooBoxWidget, self).closeEvent(event)

    def dockCloseEventTriggered(self):
        # Called by MayaQWidgetDockableMixin when the workspace control closes
        self.cleanup()


def _selectInChannelBox(plugPaths):
    """Best effort: select the channels in Maya's Channel Box for viewport middle-drag."""
    try:
        cmds.channelBox("mainChannelBox", edit=True, select=[p.lstrip("|") for p in plugPaths])
    except (RuntimeError, TypeError):
        pass


def _hideInList(fn, names, chain):
    """Remove chain[0] from names; if an ancestor is listed, list its other children instead."""
    if chain[0] in names:
        names.discard(chain[0])
        return
    for k in range(1, len(chain)):
        if chain[k] in names:
            names.discard(chain[k])
            for j in range(k, 0, -1):
                parentAttr = fn.attribute(chain[j])
                for child in mu.compoundChildren(parentAttr):
                    cname = om.MFnAttribute(child).name
                    if cname != chain[j - 1]:
                        names.add(cname)
            return


def _quickConnectTarget(config, nodeType, item):
    """(rule, targetsFn, childAttr): targetsFn(n) returns n destination plug paths.

    The highlighted plug may be the rule's attribute itself, or an array/compound
    with a direct child that has a rule (blendFalloff.target -> target[i].weightFunction).
    Arrays fill their first unconnected elements.
    """
    plug = item.plug
    chain = mu.attrChain(plug)
    rule = config.findRule(nodeType, chain)
    childAttr = None
    attr = plug.attribute()
    if rule is None and attr.hasFn(om.MFn.kCompoundAttribute):
        for child in mu.compoundChildren(attr):
            rule = config.findRule(nodeType, [om.MFnAttribute(child).name])
            if rule is not None:
                childAttr = child
                break
    if rule is None:
        return None, None, None
    base = item.path()
    suffix = "." + om.MFnAttribute(childAttr).name if childAttr is not None else ""

    def targets(n):
        if not plug.isArray:
            return [base + suffix] * min(n, 1)
        existing = set(plug.getExistingArrayAttributeIndices())
        out, i = [], 0
        while len(out) < n:
            free = True
            if i in existing:
                elem = plug.elementByLogicalIndex(i)
                dst = elem.child(childAttr) if childAttr is not None else elem
                free = not dst.isDestination
            if free:
                out.append("%s[%d]%s" % (base, i, suffix))
            i += 1
        return out

    return rule, targets, childAttr


class SettingsDialog(QtWidgets.QDialog):
    def __init__(self, config, parent=None):
        super(SettingsDialog, self).__init__(parent)
        self.config = config
        self.setWindowTitle("VoodooBox Settings")
        form = QtWidgets.QFormLayout(self)

        self.hotkey = QtWidgets.QKeySequenceEdit(QKeySequence(config.get("quickConnectHotkey") or ""), self)
        form.addRow("Quick connect hotkey", self.hotkey)

        self.batch = QtWidgets.QSpinBox(self)
        self.batch.setRange(10, 100000)
        self.batch.setValue(int(config.get("fetchBatch")))
        form.addRow("Children per batch", self.batch)

        self.timeout = QtWidgets.QDoubleSpinBox(self)
        self.timeout.setRange(0.05, 60.0)
        self.timeout.setSingleStep(0.1)
        self.timeout.setSuffix(" s")
        self.timeout.setValue(float(config.get("fetchTimeout")))
        form.addRow("Time per batch", self.timeout)

        self.precision = QtWidgets.QSpinBox(self)
        self.precision.setRange(0, 10)
        self.precision.setValue(int(config.get("precision")))
        form.addRow("Precision", self.precision)

        self.names = QtWidgets.QComboBox(self)
        self.names.addItems(["nice", "long", "short"])
        self.names.setCurrentText(config.get("nameMode"))
        form.addRow("Channel names", self.names)

        self.order = QtWidgets.QComboBox(self)
        self.order.addItem("First deformer on top", "evaluation")
        self.order.addItem("Last deformer on top (Maya Inputs order)", "stack")
        self.order.setCurrentIndex(0 if config.get("deformerOrder") != "stack" else 1)
        form.addRow("Deformer order", self.order)

        self.dragStep = QtWidgets.QDoubleSpinBox(self)
        self.dragStep.setDecimals(4)
        self.dragStep.setRange(0.0001, 1000.0)
        self.dragStep.setValue(float(config.get("dragStep")))
        form.addRow("Middle-drag step", self.dragStep)

        self.dragSens = QtWidgets.QSpinBox(self)
        self.dragSens.setRange(1, 50)
        self.dragSens.setSuffix(" px")
        self.dragSens.setValue(int(config.get("dragSensitivity")))
        form.addRow("Pixels per drag step", self.dragSens)

        self.rightAlign = QtWidgets.QCheckBox("Right-align channel names", self)
        self.rightAlign.setChecked(bool(config.get("rightAlignNames")))
        form.addRow(self.rightAlign)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel, parent=self
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def apply(self):
        s = self.config.settings
        s["quickConnectHotkey"] = self.hotkey.keySequence().toString()
        s["fetchBatch"] = self.batch.value()
        s["fetchTimeout"] = self.timeout.value()
        s["precision"] = self.precision.value()
        s["nameMode"] = self.names.currentText()
        s["deformerOrder"] = self.order.currentData()
        s["dragStep"] = self.dragStep.value()
        s["dragSensitivity"] = self.dragSens.value()
        s["rightAlignNames"] = self.rightAlign.isChecked()
        self.config.saveSettings()
