"""VoodooBox settings and JSON configuration.

Files live in <maya prefs>/voodooBox/ (override with $VOODOOBOX_PREFS):

  settings.json            UI toggles, hotkey, colours, lazy-load limits
  attributeVisibility.json {nodeType: [attr, ...]} default attributes, written the
                           first time a node type is seen. Edit freely.
  defaultConnections.json  {nodeType: {attr: {sourceNodeType, defaultPlug}}}
  inputChildren.json       {nodeType: [attr, ...]} nodes connected into these
                           attributes are shown as children of the node

defaultConnections.json and inputChildren.json are merged over the copies shipped
in voodooBox/data, so user entries win and new shipped entries still show up.
Node type keys match through inheritance: "geometryFilter" applies to every deformer.
"""

import copy
import json
import os

from maya import cmds

from . import mayaUtils as mu

_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

SETTINGS_FILE = "settings.json"
VISIBILITY_FILE = "attributeVisibility.json"
CONNECTIONS_FILE = "defaultConnections.json"
INPUT_CHILDREN_FILE = "inputChildren.json"

# Approximations of Maya's Channel Box colours. Override them in settings.json.
DEFAULT_COLORS = {
    "keyed": [221, 114, 122],
    "driven": [116, 166, 232],
    "expression": [204, 166, 239],
    "constrained": [148, 186, 255],
    "connected": [241, 241, 165],
    "muted": [205, 153, 101],
    "animLayer": [150, 205, 120],
    "locked": [92, 104, 116],
    "stateText": [20, 20, 20],
    "lockedText": [200, 200, 200],
    "selectedTree": [82, 133, 166],
    "selectedMaya": [128, 104, 58],
    "selectedBoth": [74, 158, 128],
    "dimText": [130, 130, 130],
    "warningText": [235, 160, 60],
    "nameColumn": [58, 58, 58],  # even depths (roots are depth 0)
    "nameColumnAlt": [68, 68, 68],  # odd depths
    # Name-cell tints by item type; the 4th value is the strength (0-255)
    "tintNode": [110, 150, 200, 45],
    "tintCompound": [200, 155, 85, 45],
    "tintArray": [130, 185, 110, 45],
}

DEFAULT_SETTINGS = {
    "quickConnectHotkey": "Ctrl+Shift+C",
    "autoUpdate": False,
    "syncSelection": False,
    "showAll": False,
    "showSources": False,
    "nameMode": "nice",  # nice | long | short
    "precision": 3,
    "deformerOrder": "evaluation",  # evaluation (first deformer on top) | stack (Maya Inputs order)
    "fetchBatch": 500,  # children created per expand before asking to continue
    "fetchTimeout": 0.5,  # seconds per expand before asking to continue
    "dragStep": 0.1,  # value change per middle-drag tick
    "dragSensitivity": 2,  # pixels per middle-drag tick
    "rightAlignNames": True,
    "colors": DEFAULT_COLORS,
}


def prefsDir():
    d = os.environ.get("VOODOOBOX_PREFS")
    if not d:
        try:
            d = os.path.join(cmds.internalVar(userPrefDir=True), "voodooBox")
        except Exception:
            d = os.path.join(os.path.expanduser("~"), ".voodooBox")
    if not os.path.isdir(d):
        os.makedirs(d)
    return d


def _warn(msg):
    try:
        cmds.warning("VoodooBox: " + msg)
    except Exception:
        print("VoodooBox warning: " + msg)


def readJson(path, default):
    try:
        with open(path, "r") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        _warn("could not read %s (%s); using defaults" % (path, e))
        return default


def writeJson(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def deepMerge(base, over):
    """Merge `over` into `base` in place: dicts recurse, everything else replaces."""
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            deepMerge(base[k], v)
        else:
            base[k] = copy.deepcopy(v)
    return base


class Config(object):
    def __init__(self):
        self.reload()

    def path(self, name):
        return os.path.join(self.dir, name)

    def reload(self):
        self.dir = prefsDir()
        self.settings = deepMerge(copy.deepcopy(DEFAULT_SETTINGS), readJson(self.path(SETTINGS_FILE), {}))
        self.visibility = readJson(self.path(VISIBILITY_FILE), {})

        self._userConnections = self._seed(CONNECTIONS_FILE)
        self.connections = deepMerge(readJson(os.path.join(_DATA_DIR, CONNECTIONS_FILE), {}), self._userConnections)
        self._userInputChildren = self._seed(INPUT_CHILDREN_FILE)
        self.inputChildren = deepMerge(
            readJson(os.path.join(_DATA_DIR, INPUT_CHILDREN_FILE), {}), self._userInputChildren
        )

        self._typeChains = {}
        self._rules = {}
        self._inputAttrs = {}

    def _seed(self, name):
        """User copy of a shipped file, created from the shipped one so it can be edited."""
        userPath = self.path(name)
        if not os.path.exists(userPath):
            shipped = readJson(os.path.join(_DATA_DIR, name), {})
            try:
                writeJson(userPath, shipped)
            except OSError as e:
                _warn("could not write %s (%s)" % (userPath, e))
            return shipped
        return readJson(userPath, {})

    # ------------------------------------------------------------ settings

    def get(self, key):
        return self.settings.get(key, DEFAULT_SETTINGS.get(key))

    def set(self, key, value):
        self.settings[key] = value
        self.saveSettings()

    def saveSettings(self):
        try:
            writeJson(self.path(SETTINGS_FILE), self.settings)
        except OSError as e:
            _warn("could not save settings (%s)" % e)

    def color(self, name):
        return self.settings.get("colors", {}).get(name) or DEFAULT_COLORS.get(name)

    # ------------------------------------------------------------ node types

    def typeChain(self, nodeType):
        """[base, ..., nodeType] inheritance list (cached)."""
        chain = self._typeChains.get(nodeType)
        if chain is None:
            try:
                chain = cmds.nodeType(nodeType, isTypeName=True, inherited=True) or []
            except RuntimeError:
                chain = []
            if nodeType not in chain:
                chain.append(nodeType)
            self._typeChains[nodeType] = chain
        return chain

    def rulesFor(self, nodeType):
        """{attr: rule} merged from base types to the node's own type."""
        rules = self._rules.get(nodeType)
        if rules is None:
            rules = {}
            for t in self.typeChain(nodeType):
                rules.update(self.connections.get(t, {}))
            self._rules[nodeType] = rules
        return rules

    def findRule(self, nodeType, attrNames):
        """Rule for the first of attrNames (leaf first) that has one."""
        rules = self.rulesFor(nodeType)
        for n in attrNames:
            if n in rules:
                return rules[n]
        return None

    def inputChildAttrs(self, nodeType):
        attrs = self._inputAttrs.get(nodeType)
        if attrs is None:
            attrs = set()
            for t in self.typeChain(nodeType):
                attrs.update(self.inputChildren.get(t, []))
            self._inputAttrs[nodeType] = attrs
        return attrs

    # ------------------------------------------------------------ visibility

    def visibleAttrs(self, nodeType, obj):
        """Default attributes for a node type, seeded from Channel Box flags on first sight."""
        names = self.visibility.get(nodeType)
        if names is None:
            names = mu.defaultVisibleAttrs(obj)
            self.visibility[nodeType] = names
            self.saveVisibility()
        return names

    def saveVisibility(self):
        try:
            writeJson(self.path(VISIBILITY_FILE), self.visibility)
        except OSError as e:
            _warn("could not save attribute visibility (%s)" % e)

    def setVisibleAttrs(self, nodeType, names):
        self.visibility[nodeType] = sorted(set(names))
        self.saveVisibility()

    def addConnectionRule(self, nodeType, attrName, sourceNodeType, defaultPlug):
        rule = {"sourceNodeType": sourceNodeType, "defaultPlug": defaultPlug}
        self._userConnections.setdefault(nodeType, {})[attrName] = rule
        self.connections.setdefault(nodeType, {})[attrName] = rule
        self._rules = {}
        try:
            writeJson(self.path(CONNECTIONS_FILE), self._userConnections)
        except OSError as e:
            _warn("could not save default connections (%s)" % e)
