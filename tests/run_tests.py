"""Headless VoodooBox tests. Run with mayapy:

    "C:/Program Files/Autodesk/Maya2026/bin/mayapy.exe" tests/run_tests.py
"""

import os
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["VOODOOBOX_PREFS"] = tempfile.mkdtemp(prefix="voodooBoxPrefs_")

# Maya standalone makes a QCoreApplication; widgets need a QApplication first
from PySide6 import QtWidgets as _QtW  # noqa: E402

app = _QtW.QApplication(sys.argv)

import maya.standalone  # noqa: E402

maya.standalone.initialize()

import maya.api.OpenMaya as om  # noqa: E402
from maya import cmds  # noqa: E402

from voodooBox.qt import QtCore, QtWidgets  # noqa: E402


import voodooBox.widget as vbw  # noqa: E402
from voodooBox import mayaUtils as mu  # noqa: E402
from voodooBox.config import VISIBILITY_FILE, readJson  # noqa: E402
from voodooBox.model import MayaSelectedRole  # noqa: E402

try:
    from PySide6.QtTest import QAbstractItemModelTester
except ImportError:
    QAbstractItemModelTester = None

FAILS = []


def check(cond, msg):
    if not cond:
        FAILS.append(msg)
        print("FAIL:", msg)
    else:
        print("ok:  ", msg)


def pump(ms=60):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def names(model, item):
    if item is not model.root and not item.children:
        model.fetchMore(model.indexFor(item))
    out = []
    for c in item.children:
        if c.isMore:
            out.append("<more>")
        elif c.isNode:
            out.append(mu.nodeName(c.handle.object()))
        else:
            out.append(c.attrName if c.index is None else "[%d]" % c.index)
    return out


def nodeNames(model, item):
    """Names of the node children only, in order."""
    names(model, item)
    return [mu.nodeName(c.handle.object()) for c in item.children if c.isNode]


def child(model, item, name):
    names(model, item)
    for c in item.children:
        if c.isNode and mu.nodeName(c.handle.object()) == name:
            return c
        if c.isPlug and (c.attrName == name if c.index is None else "[%d]" % c.index == name):
            return c
    raise KeyError("%s not under %s: %s" % (name, item, names(model, item)))


def value(model, item):
    return model.data(model.indexFor(item, 1))


def buildScene():
    cmds.file(new=True, force=True)
    base = cmds.polySphere()[0]
    target = cmds.polySphere()[0]
    bs = cmds.blendShape(target, base, name="blendShape1")[0]
    cl, handle = cmds.cluster(base, name="cluster1")
    bf = cmds.createNode("blendFalloff", name="blendFalloff1")
    pfs = [cmds.createNode("primitiveFalloff", name="primitiveFalloff%d" % i) for i in (1, 2, 3)]
    for i, pf in enumerate(pfs[:2]):
        cmds.connectAttr(pf + ".outputWeightFunction", "%s.target[%d].weightFunction" % (bf, i))
    cmds.connectAttr(bf + ".outputWeightFunction", cl + ".weightFunction[0]")
    nv = cmds.polyEvaluate(base, vertex=True)
    cmds.setAttr("%s.weightList[0].weights[0:%d]" % (cl, nv - 1), *([1.0] * nv), size=nv)
    return base, bs, cl, handle, bf, pfs


def run():
    base, bs, cl, handle, bf, pfs = buildScene()
    cmds.select(base)
    w = vbw.VoodooBoxWidget()
    w.resize(400, 800)
    w.show()
    model, view = w.model, w.view
    if QAbstractItemModelTester is not None:
        tester = QAbstractItemModelTester(model, QAbstractItemModelTester.FailureReportingMode.Warning)  # noqa: F841

    w.loadSelection()
    roots = model.rootItems()
    check([mu.nodeName(r.handle.object()) for r in roots] == ["pSphere1"], "load selection gives one root")
    root = roots[0]
    top = names(model, root)
    check(top[-1] == "pSphereShape1", "transform lists its shape after its attributes: %s" % top[-3:])
    kinds = [c.isNode for c in root.children]
    check(kinds == sorted(kinds), "attributes come before child nodes")
    for a in ("translate", "rotate", "scale", "visibility"):
        check(a in top, "transform shows %s by default" % a)
    check("worldMatrix" not in top, "transform hides worldMatrix by default")

    vis = readJson(os.path.join(os.environ["VOODOOBOX_PREFS"], VISIBILITY_FILE), {})
    check("translateX" in vis.get("transform", []), "visibility defaults saved to json: %s" % vis.get("transform"))

    shape = child(model, root, "pSphereShape1")
    sn = nodeNames(model, shape)
    check(sn[:2] ==["blendShape1", "cluster1"], "deformers under the mesh, first deformer on top: %s" % sn[:3])

    bsItem = child(model, shape, "blendShape1")
    bsn = names(model, bsItem)
    check("envelope" in bsn and "weight" in bsn, "blendShape shows envelope and weight: %s" % bsn)
    check("inputTarget" in bsn, "blendShape shows its default-connection attr inputTarget")
    weight = child(model, bsItem, "weight")
    w0 = child(model, weight, "[0]")
    check(model.data(model.indexFor(w0, 0)) == "pSphere2", "weight[0] shows its alias")

    # inputTarget[0].inputTargetGroup[0].inputTargetItem[6000].inputGeomTarget <- pSphereShape2.worldMesh
    it = child(model, bsItem, "inputTarget")
    it0 = child(model, it, "[0]")
    grp = child(model, it0, "inputTargetGroup")
    g0 = child(model, grp, "[0]")
    items = child(model, g0, "inputTargetItem")
    i6000 = child(model, items, "[6000]")
    geo = child(model, i6000, "inputGeomTarget")
    check(value(model, geo) == "pSphereShape2", "default connection shows only the source node: %r" % value(model, geo))

    clItem = child(model, shape, "cluster1")
    cln = nodeNames(model, clItem)
    check(cln[0] =="blendFalloff1", "falloff connected to cluster.weightFunction is its child: %s" % cln[:3])
    mat = child(model, clItem, "matrix")
    check(value(model, mat) == "cluster1Handle", "cluster.matrix shows the handle name: %r" % value(model, mat))

    bfItem = child(model, clItem, "blendFalloff1")
    check(nodeNames(model, bfItem)[:2] ==["primitiveFalloff1", "primitiveFalloff2"], "blendFalloff inputs are its children")
    pf1 = child(model, bfItem, "primitiveFalloff1")
    check("translate" in names(model, pf1), "falloff children expand to their own channels")

    # Non-default plug shows the full path
    cmds.connectAttr(handle + ".translateX", cl + ".envelope")
    pump()
    env = child(model, clItem, "envelope")
    w.srcAction.setChecked(True)
    check(value(model, env) == "cluster1Handle.translateX", "non-default connection shows node.plug: %r" % value(model, env))
    w.srcAction.setChecked(False)
    check(model.plugStateOf(env) == "connected", "connected channel state")
    cmds.disconnectAttr(handle + ".translateX", cl + ".envelope")

    # Value edits and undo
    tx = child(model, child(model, root, "translate"), "translateX")
    w.view.setCurrentIndex(model.indexFor(tx, 1))
    model.setPlugValues([tx], "+=2")
    model.setPlugValues([tx], "+=2")
    check(abs(cmds.getAttr(base + ".tx") - 4.0) < 1e-6, "relative edit +=2 twice gives 4")
    cmds.undo()
    check(abs(cmds.getAttr(base + ".tx") - 2.0) < 1e-6, "one undo reverts one edit")
    check(value(model, tx) == "2.000", "value displayed with precision: %r" % value(model, tx))
    vis_ = child(model, root, "visibility")
    model.setPlugValues([vis_], "off")
    check(cmds.getAttr(base + ".v") is False, "bool accepts on/off")

    # Middle drag: one undo chunk for the whole drag
    view.selectionModel().clearSelection()
    view.setCurrentIndex(model.indexFor(tx, 0))
    view.dragFilter._dragStart = view.visualRect(model.indexFor(tx, 0)).center()
    view._dragPressed()
    for _ in range(10):
        view._dragTick(1, 1.0)
    view._dragReleased()
    check(abs(cmds.getAttr(base + ".tx") - 3.0) < 1e-6, "middle drag of 10 ticks adds 1.0: %s" % cmds.getAttr(base + ".tx"))
    cmds.undo()
    check(abs(cmds.getAttr(base + ".tx") - 2.0) < 1e-6, "one undo reverts the whole drag")

    # The paint cache follows scene changes through the callbacks
    pump()
    check(model.cell(tx, 1)[0] == "2.000", "painted value is cached: %r" % (model.cell(tx, 1)[0],))
    cmds.setAttr(base + ".tx", 7)
    pump()
    check(model.cell(tx, 1)[0] == "7.000", "painted value updates after setAttr: %r" % (model.cell(tx, 1)[0],))
    cmds.undo()
    pump()
    check(model.cell(tx, 1)[0] == "2.000", "painted value updates after undo: %r" % (model.cell(tx, 1)[0],))

    # Middle drag respects min/max and softMin/softMax
    limNode = cmds.createNode("network")  # not in the tree, so the model's state is untouched
    cmds.addAttr(limNode, ln="lim", at="double", min=-1, max=5, smn=0, smx=2)
    limPlug = om.MSelectionList().add(limNode + ".lim").getPlug(0)
    check(mu.dragRange(limPlug, "float", 1.0) == (0.0, 2.0), "soft limits clamp inside hard limits")
    check(mu.dragRange(limPlug, "float", 3.0) == (0.0, 5.0), "past softMax the hard max applies")
    check(mu.dragRange(limPlug, "float", -0.5) == (-1.0, 2.0), "past softMin the hard min applies")
    check(mu.dragRange(om.MSelectionList().add(base + ".tx").getPlug(0), "distance", 0.0) == (None, None), "unlimited plug")
    cmds.delete(limNode)

    # States
    cmds.setKeyframe(base + ".ty")
    cmds.setAttr(base + ".sx", lock=True)
    ty = child(model, child(model, root, "translate"), "translateY")
    sx = child(model, child(model, root, "scale"), "scaleX")
    check(model.plugStateOf(ty) == "keyed", "keyed channel state")
    check(model.plugStateOf(sx) == "locked", "locked channel state")
    check(not model.isSettable(sx), "locked channel is not editable")

    # Quick connect into the blendFalloff target array
    cmds.select(pfs[2])
    tgt = child(model, bfItem, "target")
    view.setCurrentIndex(model.indexFor(tgt, 0))
    w.quickConnect()
    check(
        cmds.isConnected(pfs[2] + ".outputWeightFunction", bf + ".target[2].weightFunction"),
        "quick connect fills the next free blendFalloff target",
    )
    pump()
    check(
        nodeNames(model, bfItem)[:3] == ["primitiveFalloff1", "primitiveFalloff2", "primitiveFalloff3"],
        "new input shows up as a child after the connection callback: %s" % nodeNames(model, bfItem)[:4],
    )

    # Quick connect a mesh: transform selected, rule wants the mesh shape
    cube = cmds.polyCube()[0]
    cmds.select(cube)
    view.setCurrentIndex(model.indexFor(geo, 0))
    w.quickConnect()
    check(
        cmds.isConnected("pCubeShape1.worldMesh[0]", bs + ".inputTarget[0].inputTargetGroup[0].inputTargetItem[6000].inputGeomTarget"),
        "quick connect resolves a transform to its shape's default plug",
    )

    # GUI paths: paint every visible row, build both menus, round-trip the settings dialog
    from voodooBox import menus
    from voodooBox.widget import SettingsDialog

    view.expandAll()
    pm = view.viewport().grab()
    check(not pm.isNull(), "delegate paints without errors")
    view.selectionModel().clearSelection()
    view.selectionModel().select(model.indexFor(tx), QtCore.QItemSelectionModel.SelectionFlag.Select | QtCore.QItemSelectionModel.SelectionFlag.Rows)
    view.selectionModel().select(model.indexFor(bfItem), QtCore.QItemSelectionModel.SelectionFlag.Select | QtCore.QItemSelectionModel.SelectionFlag.Rows)
    m = menus.buildMenu(w, tx)
    labels = [a.text() for a in m.actions() if a.text()]
    check("Key Selected" in labels and "Break Connections" in labels and "Select Node" in labels, "context menu has channel and node sections")
    dlg = SettingsDialog(model.config, w)
    dlg.apply()
    check(model.config.get("quickConnectHotkey") == "Ctrl+Shift+C", "settings dialog round-trips the hotkey")
    w._installShortcut()
    check(w._shortcut is not None and w._shortcut.key().toString() == "Ctrl+Shift+C", "quick connect shortcut installed")
    view.collapseAll()

    # Deletion prune
    cmds.delete(pfs[1])
    pump()
    check("primitiveFalloff2" not in names(model, bfItem), "deleted node is removed from the tree")

    # Rename is picked up live
    cmds.rename(pfs[0], "renamedFalloff")
    check("renamedFalloff" in names(model, bfItem), "rename shows without a rebuild")

    # Lazy loading with a warning row
    model.config.settings["fetchBatch"] = 50
    w.allAction.setChecked(True)

    def kinds(item):
        names(model, item)
        return ["more" if c.isMore else ("node" if c.isNode else "attr") for c in item.children]

    rootKinds = kinds(model.rootItems()[0])
    check(
        rootKinds[-2:] == ["more", "node"] and rootKinds.count("node") == 1,
        "batch limit leaves child nodes loaded below the load-more row: %s" % rootKinds[-3:],
    )
    r0 = model.rootItems()[0]
    model.loadMore(r0.children[rootKinds.index("more")], everything=True)
    rootKinds = kinds(r0)
    check("more" not in rootKinds and rootKinds == sorted(rootKinds), "loaded attributes go above the child nodes")
    check(all(c.row == n for n, c in enumerate(r0.children)), "rows stay numbered after a middle insert")

    clItem =child(model, child(model, model.rootItems()[0], "pSphereShape1"), "cluster1")
    wl = child(model, clItem, "weightList")
    wl0 = child(model, wl, "[0]")
    weights = child(model, wl0, "weights")
    n = names(model, weights)
    check(n[-1] == "<more>" and len(n) == 51, "large array stops at the batch limit with a warning row (%d rows)" % len(n))
    more = weights.children[-1]
    model.loadMore(more, everything=True)
    total = len(cmds.getAttr(cl + ".weightList[0].weights", multiIndices=True))
    check(len(weights.children) == total, "load all realizes all %d elements (got %d, last more=%s)" % (total, len(weights.children), weights.children[-1].isMore))
    w.allAction.setChecked(False)
    model.config.settings["fetchBatch"] = 500

    # Text filter
    w.filterEdit.setText("env")
    w._applyFilter()
    shape = child(model, model.rootItems()[0], "pSphereShape1")
    clItem = child(model, shape, "cluster1")
    plugsLeft = [c.attrName for c in clItem.children if c.isPlug]
    check(plugsLeft == ["envelope"], "filter keeps only matching attributes: %s" % plugsLeft)
    w.filterEdit.setText("")
    w._applyFilter()

    # Hide by default for this node type
    root = model.rootItems()[0]
    tx = child(model, child(model, root, "translate"), "translateX")
    w.setDefaultVisible([tx], False)
    root = model.rootItems()[0]
    tn = names(model, child(model, root, "translate"))
    check(tn == ["translateY", "translateZ"], "hiding translateX splits the listed compound: %s" % tn)
    check("translateX" not in readJson(os.path.join(os.environ["VOODOOBOX_PREFS"], VISIBILITY_FILE), {})["transform"], "hide is saved")

    # Auto update and three-state selection
    w.autoAction.setChecked(True)
    cmds.select(cube)
    pump()
    check([mu.nodeName(r.handle.object()) for r in model.rootItems()] == ["pCube1"], "auto-update follows the Maya selection")
    check(model.data(model.indexFor(model.rootItems()[0]), MayaSelectedRole), "root shows as Maya-selected")
    w.autoAction.setChecked(False)

    # Sync tree -> Maya
    w.addSelection()
    cmds.select(base)
    w.model.addRoots([mu.toMObject(base)])
    w.syncAction.setChecked(True)
    sphereRoot = [r for r in model.rootItems() if mu.nodeName(r.handle.object()) == "pSphere1"][0]
    view.selectionModel().clearSelection()
    view.setCurrentIndex(model.indexFor(sphereRoot))
    check(cmds.ls(sl=True) == ["pSphere1"], "tree selection syncs to Maya: %s" % cmds.ls(sl=True))
    w.syncAction.setChecked(False)

    # New scene clears the tree and node callbacks
    cmds.file(new=True, force=True)
    pump()
    check(not model.rootItems() and not w._callbacks.nodeIds, "new scene clears tree and node callbacks")

    w.close()
    check(w._cleaned and not w._callbacks.globalIds, "close removes every callback")


if __name__ == "__main__":
    try:
        run()
    except Exception:
        traceback.print_exc()
        FAILS.append("exception")
    print("\n%d failure(s)" % len(FAILS))
    sys.stdout.flush()
    maya.standalone.uninitialize()
    os._exit(1 if FAILS else 0)
