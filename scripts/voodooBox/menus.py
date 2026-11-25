"""Right-click menu modelled on Maya's Channel Box menu, plus VoodooBox extras."""

import functools

from maya import cmds, mel

from . import mayaUtils as mu
from .qt import QActionGroup, QtWidgets


def _warn(msg):
    cmds.warning("VoodooBox: " + msg)


def _run(label, fn, *args):
    """Run fn in one undo chunk; Maya errors become warnings."""
    try:
        with mu.undoChunk("VoodooBox " + label):
            fn(*args)
    except RuntimeError as e:
        _warn("%s failed: %s" % (label, str(e).strip()))


def _each(paths, fn):
    for p in paths:
        try:
            fn(p)
        except RuntimeError as e:
            _warn("%s: %s" % (p, str(e).strip()))


def keySelected(paths, breakdown=False):
    cmds.setKeyframe(paths, breakdown=breakdown)


def breakConnections(items):
    for it in items:
        src = mu.directSource(it.plug)
        if src is None:
            continue
        srcNode = src.node()
        srcPath = mu.plugPath(srcNode, src)
        cmds.disconnectAttr(srcPath, it.path())
        # The Channel Box deletes the animation curve rather than orphaning it
        if mu.typeName(srcNode).startswith("animCurve"):
            if not cmds.listConnections(mu.nodePath(srcNode), source=False, destination=True):
                cmds.delete(mu.nodePath(srcNode))


def selectConnection(items):
    nodes = []
    for it in items:
        src = mu.realSource(it.plug)
        if src is not None:
            nodes.append(mu.nodePath(src.node()))
    if nodes:
        cmds.select(nodes, replace=True)


def deleteAttributes(items):
    for it in items:
        if it.dynamic and it.index is None:
            cmds.deleteAttr(it.path())


def openExpressionEditor(item):
    node = mu.nodePath(item.node)
    mel.eval('expressionEditor EE "%s" "%s";' % (node, item.attrName))


def openSetDrivenKey(items):
    cmds.select(sorted({mu.nodePath(i.node) for i in items}), replace=True)
    mel.eval("SetDrivenKeyOptions;")


def showAttributeEditor(item):
    mel.eval('showEditor "%s";' % mu.nodePath(item.handle.object()))


def _addAction(menu, text, slot, enabled=True, shortcut=None):
    a = menu.addAction(text)
    a.triggered.connect(lambda *_: slot())
    a.setEnabled(enabled)
    if shortcut:
        a.setShortcut(shortcut)
    return a


def buildMenu(widget, clicked):
    """Menu for the current tree selection. `clicked` is the item under the cursor."""
    view = widget.view
    model = widget.model
    menu = QtWidgets.QMenu(view)

    if clicked is not None and clicked.isMore:
        _addAction(menu, "Load More", lambda: model.loadMore(clicked))
        _addAction(menu, "Load All", lambda: model.loadMore(clicked, everything=True))
        return menu

    items = view.selectedItems()
    plugs = [i for i in items if i.isPlug and i.alive()]
    nodes = [i for i in items if i.isNode and i.alive()]
    paths = [p.path() for p in plugs]
    run = _run

    if plugs:
        _addAction(menu, "Key Selected", lambda: run("Key", keySelected, paths))
        _addAction(menu, "Breakdown Selected", lambda: run("Breakdown", keySelected, paths, True))
        _addAction(menu, "Mute Selected", lambda: run("Mute", _each, paths, lambda p: cmds.mute(p)))
        _addAction(
            menu, "Unmute Selected", lambda: run("Unmute", _each, paths, lambda p: cmds.mute(p, disable=True, force=True))
        )
        menu.addSeparator()
        _addAction(menu, "Cut Selected", lambda: run("Cut Keys", _each, paths, lambda p: cmds.cutKey(p)))
        _addAction(menu, "Copy Selected", lambda: run("Copy Keys", _each, paths, lambda p: cmds.copyKey(p)))
        _addAction(menu, "Paste Selected", lambda: run("Paste Keys", _each, paths, lambda p: cmds.pasteKey(p)))
        _addAction(menu, "Delete Selected", lambda: run("Delete Keys", _each, paths, lambda p: cmds.cutKey(p, clear=True)))
        menu.addSeparator()
        hasInput = any(mu.directSource(p.plug) is not None for p in plugs)
        _addAction(menu, "Break Connections", lambda: run("Break Connections", breakConnections, plugs), hasInput)
        _addAction(menu, "Select Connection", lambda: selectConnection(plugs), hasInput)
        menu.addSeparator()
        _addAction(menu, "Lock Selected", lambda: run("Lock", _each, paths, lambda p: cmds.setAttr(p, lock=True)))
        _addAction(menu, "Unlock Selected", lambda: run("Unlock", _each, paths, lambda p: cmds.setAttr(p, lock=False)))
        _addAction(
            menu,
            "Hide Selected",
            lambda: run("Hide", _each, paths, lambda p: cmds.setAttr(p, keyable=False, channelBox=False)),
        )
        _addAction(
            menu,
            "Lock and Hide Selected",
            lambda: run("Lock and Hide", _each, paths, lambda p: cmds.setAttr(p, lock=True, keyable=False, channelBox=False)),
        )
        _addAction(
            menu,
            "Make Selected Nonkeyable",
            lambda: run("Make Nonkeyable", _each, paths, lambda p: cmds.setAttr(p, keyable=False, channelBox=True)),
        )
        _addAction(
            menu, "Make Selected Keyable", lambda: run("Make Keyable", _each, paths, lambda p: cmds.setAttr(p, keyable=True))
        )
        menu.addSeparator()
        _addAction(menu, "Expressions...", lambda: openExpressionEditor(plugs[0]))
        _addAction(menu, "Set Driven Key...", lambda: openSetDrivenKey(plugs))
        _addAction(
            menu,
            "Delete Attribute",
            lambda: run("Delete Attribute", deleteAttributes, plugs),
            any(p.dynamic and p.index is None for p in plugs),
        )
        menu.addSeparator()

        vb = menu.addMenu("VoodooBox")
        _addAction(
            vb,
            "Quick Connect Selected Object",
            widget.quickConnect,
            shortcut=widget.config.get("quickConnectHotkey"),
        )
        single = plugs[0] if len(plugs) == 1 else None
        _addAction(
            vb,
            "Make This Connection the Default",
            lambda: widget.saveConnectionRule(single),
            single is not None and mu.realSource(single.plug) is not None,
        )
        vb.addSeparator()
        _addAction(vb, "Show by Default for This Node Type", lambda: widget.setDefaultVisible(plugs, True))
        _addAction(vb, "Hide by Default for This Node Type", lambda: widget.setDefaultVisible(plugs, False))
        vb.addSeparator()
        _addAction(vb, "Copy Plug Path", lambda: QtWidgets.QApplication.clipboard().setText("\n".join(paths)))

    if nodes:
        if plugs:
            menu.addSeparator()
        npaths = [mu.nodePath(n.handle.object()) for n in nodes]
        _addAction(menu, "Select Node", lambda: cmds.select(npaths, replace=True))
        _addAction(menu, "Add Node to Selection", lambda: cmds.select(npaths, add=True))
        _addAction(menu, "Attribute Editor", lambda: showAttributeEditor(nodes[0]))
        _addAction(menu, "Add as Root", lambda: model.addRoots([n.handle.object() for n in nodes]))
        roots = [n for n in nodes if n.parent is model.root]
        _addAction(menu, "Remove From VoodooBox", lambda: model.removeRoots(roots), bool(roots))
        _addAction(menu, "Copy Node Path", lambda: QtWidgets.QApplication.clipboard().setText("\n".join(npaths)))

    if not menu.isEmpty():
        menu.addSeparator()
    _settingsMenu(menu.addMenu("Settings"), widget)
    return menu


def _settingsMenu(menu, widget):
    cfg = widget.config

    names = menu.addMenu("Channel Names")
    group = QActionGroup(names)
    for label, mode in (("Nice", "nice"), ("Long", "long"), ("Short", "short")):
        a = names.addAction(label)
        a.setCheckable(True)
        a.setChecked(cfg.get("nameMode") == mode)
        a.triggered.connect(functools.partial(widget.setSetting, "nameMode", mode, True))
        group.addAction(a)

    speed = menu.addMenu("Slider Speed")
    group = QActionGroup(speed)
    for label, step in (("Slow", 0.01), ("Medium", 0.1), ("Fast", 1.0)):
        a = speed.addAction(label)
        a.setCheckable(True)
        a.setChecked(abs(float(cfg.get("dragStep")) - step) < 1e-9)
        a.triggered.connect(functools.partial(widget.setSetting, "dragStep", step, False))
        group.addAction(a)

    prec = menu.addMenu("Precision")
    group = QActionGroup(prec)
    for p in (0, 1, 2, 3, 4, 5, 6):
        a = prec.addAction(str(p))
        a.setCheckable(True)
        a.setChecked(int(cfg.get("precision")) == p)
        a.triggered.connect(functools.partial(widget.setSetting, "precision", p, False))
        group.addAction(a)

    menu.addSeparator()
    menu.addAction("VoodooBox Settings...").triggered.connect(lambda *_: widget.openSettings())

