"""VoodooBox: a lazily evaluated, Channel Box style node and deformer inspector.

    import voodooBox
    voodooBox.show()                 # docked as a tab next to the Channel Box
    voodooBox.show(tabToChannelBox=False, floating=True)
"""

from maya import cmds

__version__ = "0.1.0"

_instance = None
WORKSPACE_CONTROL = "VoodooBoxWorkspaceControl"
_RESTORE_SCRIPT = "import voodooBox; voodooBox.restore()"


def instance():
    """The open VoodooBox widget, or None."""
    global _instance
    if _instance is not None:
        from .qt import shiboken

        if not shiboken.isValid(_instance):
            _instance = None
    return _instance


def _new():
    from .widget import VoodooBoxWidget

    return VoodooBoxWidget()


def show(tabToChannelBox=True, floating=False):
    """Open VoodooBox, replacing any open copy."""
    global _instance
    close()
    from .widget import MayaQWidgetDockableMixin

    _instance = _new()
    if MayaQWidgetDockableMixin is None:
        _instance.show()
        return _instance
    _instance.show(dockable=True, floating=floating, retain=False, uiScript=_RESTORE_SCRIPT, width=320, height=600)
    if tabToChannelBox and not floating:
        try:
            cmds.workspaceControl(WORKSPACE_CONTROL, edit=True, tabToControl=("ChannelBoxLayerEditor", -1))
        except RuntimeError:
            pass
    installRuntimeCommands()
    return _instance


def restore():
    """uiScript entry point: Maya calls this to rebuild the panel in a saved layout."""
    global _instance
    from maya import OpenMayaUI as omui

    restoredControl = omui.MQtUtil.getCurrentParent()
    if instance() is None:
        _instance = _new()
    mixinPtr = omui.MQtUtil.findControl(_instance.objectName())
    omui.MQtUtil.addWidgetToMayaLayout(int(mixinPtr), int(restoredControl))
    installRuntimeCommands()


def close():
    global _instance
    w = instance()
    if w is not None:
        w.cleanup()
    if cmds.workspaceControl(WORKSPACE_CONTROL, query=True, exists=True):
        cmds.workspaceControl(WORKSPACE_CONTROL, edit=True, close=True)
        try:
            cmds.deleteUI(WORKSPACE_CONTROL, control=True)
        except RuntimeError:
            pass
    elif w is not None:
        w.close()
    _instance = None


def quickConnect():
    """Hotkey Editor entry point (see installRuntimeCommands)."""
    w = instance()
    if w is None:
        cmds.warning("VoodooBox is not open")
        return
    w.quickConnect()


def installRuntimeCommands():
    """Register VoodooBox commands so they can be bound in the Hotkey Editor (Custom Scripts)."""
    cmdsToAdd = {
        "VoodooBoxShow": ("Open VoodooBox", "import voodooBox; voodooBox.show()"),
        "VoodooBoxQuickConnect": (
            "Connect the selected object's default plug into the highlighted VoodooBox channel",
            "import voodooBox; voodooBox.quickConnect()",
        ),
    }
    for name, (annotation, command) in cmdsToAdd.items():
        try:
            if not cmds.runTimeCommand(name, exists=True):
                cmds.runTimeCommand(
                    name, annotation=annotation, category="Custom Scripts.VoodooBox", commandLanguage="python", command=command
                )
        except RuntimeError:
            pass
