"""Maya queries for VoodooBox.

Reads go through OpenMaya 2.0 so they stay fast on big nodes. Edits go through
maya.cmds so they are undoable.
"""

import contextlib
import math
import re

import maya.api.OpenMaya as om
from maya import cmds

SIMPLE_KINDS = frozenset(("bool", "int", "float", "distance", "angle", "time", "enum", "string"))
NUMERIC_KINDS = frozenset(("int", "float", "distance", "angle", "time"))

# Shape input plugs, then the geometry inputs of nodes that sit between deformers
_SHAPE_INPUTS = ("inMesh", "create", "latticeInput")
_PASSTHROUGH_INPUTS = ("inputGeometry", "inputPolymesh", "inMesh", "inputSurface", "inputCurve", "create")

_INT_TYPES = tuple(
    getattr(om.MFnNumericData, n)
    for n in ("kByte", "kChar", "kShort", "kInt", "kLong", "kInt64", "kAddr")
    if hasattr(om.MFnNumericData, n)
)
_FLOAT_TYPES = (om.MFnNumericData.kFloat, om.MFnNumericData.kDouble)


@contextlib.contextmanager
def undoChunk(name="VoodooBox"):
    """Group every cmds edit inside the block into one undo step."""
    cmds.undoInfo(openChunk=True, chunkName=name)
    try:
        yield
    finally:
        cmds.undoInfo(closeChunk=True)


# ---------------------------------------------------------------- nodes


def handleHash(obj):
    return om.MObjectHandle(obj).hashCode()


def typeName(obj):
    return om.MFnDependencyNode(obj).typeName


def nodePath(obj):
    """Unique name usable by cmds: full DAG path for DAG nodes."""
    if obj.hasFn(om.MFn.kDagNode):
        return om.MDagPath.getAPathTo(obj).fullPathName()
    return om.MFnDependencyNode(obj).name()


def nodeName(obj):
    """Short display name: shortest unique DAG path, or the node name."""
    if obj.hasFn(om.MFn.kDagNode):
        return om.MDagPath.getAPathTo(obj).partialPathName()
    return om.MFnDependencyNode(obj).name()


def toMObject(name):
    sel = om.MSelectionList()
    sel.add(name)
    return sel.getDependNode(0)


def selectedNodes():
    """Selected nodes in selection order (components resolve to their shape)."""
    sel = om.MGlobal.getActiveSelectionList()
    out, seen = [], set()
    for i in range(sel.length()):
        try:
            obj = sel.getDependNode(i)
        except RuntimeError:
            continue
        h = handleHash(obj)
        if h not in seen:
            seen.add(h)
            out.append(obj)
    return out


def shapes(obj):
    """Non-intermediate shapes under a transform."""
    if not obj.hasFn(om.MFn.kTransform):
        return []
    dag = om.MDagPath.getAPathTo(obj)
    out = []
    for i in range(dag.childCount()):
        child = dag.child(i)
        if child.hasFn(om.MFn.kShape) and not om.MFnDagNode(child).isIntermediateObject:
            out.append(child)
    return out


def _firstPlug(fn, names):
    for n in names:
        if fn.hasAttribute(n):
            return fn.findPlug(n, False)
    return None


def deformerChain(shapeObj):
    """Deformers feeding a shape, closest to the shape first.

    Walks upstream from the shape's geometry input. Deformers are followed through
    their matching input[i].inputGeometry; groupParts and poly history are passed
    through so deformers above them are still found.
    """
    fn = om.MFnDependencyNode(shapeObj)
    plug = _firstPlug(fn, _SHAPE_INPUTS)
    out, seen = [], set()
    while plug is not None:
        src = plug.source()
        if src.isNull:
            break
        node = src.node()
        h = handleHash(node)
        if h in seen:
            break
        seen.add(h)
        nfn = om.MFnDependencyNode(node)
        plug = None
        if node.hasFn(om.MFn.kGeometryFilt):
            out.append(node)
            idx = src.logicalIndex() if src.isElement else 0
            try:
                elem = nfn.findPlug("input", False).elementByLogicalIndex(idx)
                plug = elem.child(nfn.attribute("inputGeometry"))
            except RuntimeError:
                plug = None
        elif not node.hasFn(om.MFn.kShape):
            plug = _firstPlug(nfn, _PASSTHROUGH_INPUTS)
    return out


def attrChain(plug):
    """Attribute long names from the plug's attribute up through its parents."""
    names = []
    attr = plug.attribute()
    while not attr.isNull():
        fa = om.MFnAttribute(attr)
        names.append(fa.name)
        attr = fa.parent
    return names


def _indexPath(plug):
    """Logical indices from the root of the plug, for sorting."""
    out = []
    p = plug
    while True:
        if p.isElement:
            out.append(p.logicalIndex())
            p = p.array()
        elif p.isChild:
            p = p.parent()
        else:
            break
    return tuple(reversed(out))


def inputChildren(obj, attrNames):
    """Nodes connected into any plug at or below the given attributes.

    Returns [(sourceMObject, destinationMPlug)] sorted by the destination's
    logical index path, one entry per source node.
    """
    fn = om.MFnDependencyNode(obj)
    try:
        conns = fn.getConnections()
    except RuntimeError:
        return []
    found = []
    for dst in conns:
        if not dst.isDestination:
            continue
        if not attrNames.intersection(attrChain(dst)):
            continue
        src = dst.source()
        if src.isNull:
            continue
        found.append((_indexPath(dst), src.node(), dst))
    found.sort(key=lambda t: t[0])
    out, seen = [], set()
    for _, node, dst in found:
        h = handleHash(node)
        if h not in seen:
            seen.add(h)
            out.append((node, dst))
    return out


# ---------------------------------------------------------------- plugs


def plugPath(nodeObj, plug):
    """'|full|path.attr[0].child' for cmds."""
    return nodePath(nodeObj) + "." + plug.partialName(False, True, True, False, True, True)


def plugKind(plug):
    if plug.isArray:
        return "array"
    if plug.isCompound:
        return "compound"
    attr = plug.attribute()
    if attr.hasFn(om.MFn.kEnumAttribute):
        return "enum"
    if attr.hasFn(om.MFn.kUnitAttribute):
        ut = om.MFnUnitAttribute(attr).unitType()
        return {
            om.MFnUnitAttribute.kAngle: "angle",
            om.MFnUnitAttribute.kDistance: "distance",
            om.MFnUnitAttribute.kTime: "time",
        }.get(ut, "other")
    if attr.hasFn(om.MFn.kNumericAttribute):
        nt = om.MFnNumericAttribute(attr).numericType()
        if nt == om.MFnNumericData.kBoolean:
            return "bool"
        if nt in _FLOAT_TYPES:
            return "float"
        if nt in _INT_TYPES:
            return "int"
        return "other"
    if attr.hasFn(om.MFn.kTypedAttribute):
        at = om.MFnTypedAttribute(attr).attrType()
        if at == om.MFnData.kString:
            return "string"
        if at == om.MFnData.kMatrix:
            return "matrix"
        return "data"
    if attr.hasFn(om.MFn.kMatrixAttribute) or attr.hasFn(om.MFn.kFloatMatrixAttribute):
        return "matrix"
    if attr.hasFn(om.MFn.kMessageAttribute):
        return "message"
    return "other"


def realSource(plug):
    """The plug driving this one, looking through unitConversion nodes, or None."""
    try:
        src = plug.source()
    except RuntimeError:
        return None
    for _ in range(4):
        if src.isNull:
            return None
        node = src.node()
        if not node.hasFn(om.MFn.kUnitConversion):
            break
        up = om.MFnDependencyNode(node).findPlug("input", False).source()
        if up.isNull:
            break
        src = up
    return None if src.isNull else src


def directSource(plug):
    try:
        src = plug.source()
    except RuntimeError:
        return None
    return None if src.isNull else src


def plugState(plug, src):
    """Channel Box colour key for a plug: keyed, driven, connected, locked, ..."""
    if src is not None:
        node = src.node()
        t = om.MFnDependencyNode(node).typeName
        if t.startswith("animCurveT"):
            return "keyed"
        if t.startswith("animCurveU") or t == "blendWeighted":
            return "driven"
        if t == "expression":
            return "expression"
        if t == "pairBlend" or node.hasFn(om.MFn.kConstraint):
            return "constrained"
        if t == "mute":
            return "muted"
        if t.startswith("animBlendNode"):
            return "animLayer"
        return "connected"
    if plug.isLocked:
        return "locked"
    return None


def enumFields(attr):
    """[(value, name)] for an enum attribute."""
    fn = om.MFnEnumAttribute(attr)
    out = []
    try:
        lo, hi = fn.getMin(), fn.getMax()
    except RuntimeError:
        return out
    for v in range(lo, hi + 1):
        try:
            out.append((v, fn.fieldName(v)))
        except RuntimeError:
            pass
    return out


def readValue(plug, kind):
    """Value in UI units, or None if it can't be read."""
    try:
        if kind == "bool":
            return plug.asBool()
        if kind == "int":
            return plug.asInt()
        if kind == "float":
            return plug.asDouble()
        if kind == "distance":
            return plug.asMDistance().asUnits(om.MDistance.uiUnit())
        if kind == "angle":
            return plug.asMAngle().asUnits(om.MAngle.uiUnit())
        if kind == "time":
            return plug.asMTime().asUnits(om.MTime.uiUnit())
        if kind == "enum":
            return plug.asShort()
        if kind == "string":
            return plug.asString()
    except (RuntimeError, TypeError):
        return None
    return None


_UI_UNIT = {
    "distance": om.MDistance.uiUnit,
    "angle": om.MAngle.uiUnit,
    "time": om.MTime.uiUnit,
}


def dragRange(plug, kind, base):
    """(lo, hi) in UI units that a middle-drag starting at `base` may reach; None is unbounded.

    Hard min/max always clamp. A soft limit clamps too, unless `base` is already past it.
    """
    attr = plug.attribute()
    if attr.hasFn(om.MFn.kUnitAttribute):
        fn = om.MFnUnitAttribute(attr)
    elif attr.hasFn(om.MFn.kNumericAttribute):
        fn = om.MFnNumericAttribute(attr)
    else:
        return None, None

    def get(has, getter):
        try:
            if not has():
                return None
            v = getter()
        except RuntimeError:
            return None
        return v.asUnits(_UI_UNIT[kind]()) if kind in _UI_UNIT else float(v)

    lo, hi = get(fn.hasMin, fn.getMin), get(fn.hasMax, fn.getMax)
    smin, smax = get(fn.hasSoftMin, fn.getSoftMin), get(fn.hasSoftMax, fn.getSoftMax)
    if smin is not None and base >= smin:
        lo = smin if lo is None else max(lo, smin)
    if smax is not None and base <= smax:
        hi = smax if hi is None else min(hi, smax)
    return lo, hi


def formatValue(plug, kind, value, precision):
    if value is None:
        return ""
    if kind == "bool":
        return "on" if value else "off"
    if kind == "int":
        return str(value)
    if kind == "enum":
        try:
            return om.MFnEnumAttribute(plug.attribute()).fieldName(value)
        except RuntimeError:
            return str(value)
    if kind == "string":
        return value
    s = "%.*f" % (precision, value)
    if s.startswith("-") and float(s) == 0.0:
        s = s[1:]
    return s


_REL = re.compile(r"^\s*([+\-*/])=\s*(.+)$")
_SAFE_EXPR = re.compile(r"^[\d\s.eE+\-*/()]+$")


def _number(text):
    text = text.strip()
    try:
        return float(text)
    except ValueError:
        pass
    if not _SAFE_EXPR.match(text):
        raise ValueError("not a number: %r" % text)
    value = eval(text, {"__builtins__": {}}, {})  # digits and arithmetic only, checked above
    return float(value)


def parseInput(text, kind, plug, current):
    """Turn Channel Box style input into a value for cmds.setAttr.

    Numbers accept arithmetic and relative edits (+=, -=, *=, /=) applied to
    each channel's current value. Bools take on/off/1/0/true/false/yes/no.
    Enums take a field name or its index.
    """
    if kind == "string":
        return text
    t = text.strip()
    if kind == "bool":
        low = t.lower()
        if low in ("on", "1", "true", "yes", "1.0"):
            return True
        if low in ("off", "0", "false", "no", "0.0"):
            return False
        return bool(_number(t))
    if kind == "enum":
        for v, name in enumFields(plug.attribute()):
            if name.lower() == t.lower():
                return v
        return int(_number(t))
    m = _REL.match(t)
    if m:
        op, operand = m.group(1), _number(m.group(2))
        base = current if current is not None else 0.0
        value = {
            "+": lambda: base + operand,
            "-": lambda: base - operand,
            "*": lambda: base * operand,
            "/": lambda: base / operand,
        }[op]()
    else:
        value = _number(t)
    if kind == "int":
        return int(math.floor(value + 0.5))
    return value


def readMatrix(path):
    """The 16 values of a matrix plug, row major, or None."""
    try:
        return cmds.getAttr(path)
    except (RuntimeError, ValueError):
        return None


def setValue(path, kind, value):
    if kind == "string":
        cmds.setAttr(path, value, type="string")
    else:
        cmds.setAttr(path, value)


# ---------------------------------------------------------------- visibility


def defaultVisibleAttrs(obj):
    """Static attributes the Channel Box shows for this node's type.

    Keyable or channelBox, not hidden, and not nested inside an array (those
    only show up in the Channel Box as existing elements). Children of a listed
    compound are left out because listing the compound already shows them.
    """
    fn = om.MFnDependencyNode(obj)
    picked = []
    for i in range(fn.attributeCount()):
        fa = om.MFnAttribute(fn.attribute(i))
        if fa.dynamic or fa.hidden or not (fa.keyable or fa.channelBox):
            continue
        anc, nested = [], False
        p = fa.parent
        while not p.isNull():
            pf = om.MFnAttribute(p)
            if pf.array:
                nested = True
                break
            anc.append(pf.name)
            p = pf.parent
        if not nested:
            picked.append((fa.name, anc))
    names = {n for n, _ in picked}
    return sorted(n for n, anc in picked if not names.intersection(anc))


def attrAncestors(fn, names):
    """Names of every compound above the given attributes."""
    out = set()
    for n in names:
        if not fn.hasAttribute(n):
            continue
        p = om.MFnAttribute(fn.attribute(n)).parent
        while not p.isNull():
            pf = om.MFnAttribute(p)
            out.add(pf.name)
            p = pf.parent
    return out


def compoundChildren(attr):
    fn = om.MFnCompoundAttribute(attr)
    return [fn.child(i) for i in range(fn.numChildren())]


# ---------------------------------------------------------------- connections


def _ruleTypes(rule):
    t = rule.get("sourceNodeType")
    if not t:
        return []
    return [t] if isinstance(t, str) else list(t)


def matchesRule(config, srcPlug, rule):
    """True if srcPlug is the rule's default plug on an allowed node type."""
    fa = om.MFnAttribute(srcPlug.attribute())
    if rule.get("defaultPlug") not in (fa.name, fa.shortName):
        return False
    types = _ruleTypes(rule)
    if not types:
        return True
    chain = config.typeChain(typeName(srcPlug.node()))
    return any(t in chain for t in types)


def ruleSourcePath(config, obj, rule):
    """Plug path of the rule's default plug on obj, or on one of obj's shapes."""
    types = _ruleTypes(rule)
    attrName = rule.get("defaultPlug")
    for cand in [obj] + shapes(obj):
        if types and not any(t in config.typeChain(typeName(cand)) for t in types):
            continue
        fn = om.MFnDependencyNode(cand)
        if not fn.hasAttribute(attrName):
            continue
        plug = fn.findPlug(attrName, False)
        return nodePath(cand) + "." + attrName + ("[0]" if plug.isArray else "")
    return None
