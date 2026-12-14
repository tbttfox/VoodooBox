"""Lazily populated item model for VoodooBox.

Every item computes a cheap list of child "specs" the first time Qt asks about
its children, then creates real child items in batches from fetchMore(). When a
batch hits the count or time limit, a MoreItem row is appended so the user
decides whether to keep going.

Tree shape (a node's attributes come before its child nodes):
    NodeItem (root, any node)
      PlugItem                    top-level attributes that pass the visibility filter
        PlugItem                  compound children / existing array elements
      NodeItem (shape)            transforms list their non-intermediate shapes
        NodeItem (deformer)       shapes list their deformer chain
          NodeItem (input)        nodes connected into inputChildren.json attributes
"""

import html
import math
import time
from collections import defaultdict

import maya.api.OpenMaya as om
from maya import cmds

from . import mayaUtils as mu
from .qt import QtCore, QtGui, Qt

StateRole = Qt.UserRole + 1
MayaSelectedRole = Qt.UserRole + 2

NAME_COL, VALUE_COL = 0, 1
DRAG_KINDS = mu.NUMERIC_KINDS | {"bool", "enum"}
FLOAT_KINDS = frozenset(("float", "distance", "angle", "time"))  # all shown as plain floats


class AttrContext(object):
    """Per-node attribute filter: default visibility plus the text filter.

    classify() returns (show, visAll, textAll, dim). visAll/textAll mean every
    descendant passes that half of the filter; dim means the plug is only shown
    because "show all" is on.
    """

    def __init__(self, model, obj, nodeType):
        fn = om.MFnDependencyNode(obj)
        cfg = model.config
        listed = set(cfg.visibleAttrs(nodeType, obj))
        listed.update(cfg.rulesFor(nodeType))  # quick-connect targets are always useful
        text = model.filterText.strip().lower()
        matched = set()
        for i in range(fn.attributeCount()):
            fa = om.MFnAttribute(fn.attribute(i))
            if fa.dynamic and not fa.hidden and (fa.keyable or fa.channelBox):
                listed.add(fa.name)
            if text and (text in fa.name.lower() or text in fa.shortName.lower()):
                matched.add(fa.name)

        # aliases (blendShape target names) match individual array elements
        self.aliasElems = defaultdict(set)
        if text:
            try:
                aliases = fn.getAliasList()
            except RuntimeError:
                aliases = []
            for alias, real in aliases:
                if text in alias.lower() and real.endswith("]") and "." not in real:
                    base, _, idx = real[:-1].partition("[")
                    try:
                        self.aliasElems[base].add(int(idx))
                    except ValueError:
                        pass

        self.listed = listed
        self.listedAnc = mu.attrAncestors(fn, listed)
        self.text = text
        self.matched = matched
        self.matchedAnc = mu.attrAncestors(fn, matched) | set(self.aliasElems)

    def classify(self, name, parentVisAll, parentTextAll, showAll):
        if parentVisAll or name in self.listed:
            vis, visAll = True, True
        elif name in self.listedAnc:
            vis, visAll = True, False
        else:
            vis, visAll = False, False

        if not self.text or parentTextAll or name in self.matched:
            txt, textAll = True, True
        elif name in self.matchedAnc:
            txt, textAll = True, False
        else:
            txt, textAll = False, False

        return (vis or showAll) and txt, visAll, textAll, not vis


class BaseItem(object):
    isNode = isPlug = isMore = False

    def __init__(self, parent):
        self.parent = parent
        self.depth = parent.depth + 1 if parent is not None else -1  # roots are 0
        self.children = []
        self.row = 0
        self._specs = None
        self._tailStart = 0  # specs from here on are child nodes (see setSpecs)
        self.resetFetch()
        self._cells = None  # [generation, name cell, value cell, settable]; see VoodooModel.cell
        self._bg = None  # (colour generation, name background, branch stripe colours)

    def key(self):
        return ("root",)

    def buildSpecs(self, model):
        return []

    def specKey(self, spec):
        return spec[0:2]

    def makeChild(self, model, spec):
        return None

    def specs(self, model):
        if self._specs is None:
            self.setSpecs(self.buildSpecs(model))
        return self._specs

    def setSpecs(self, specs):
        """Specs are attributes then child nodes. Batch limits only apply to the attributes;
        the child nodes (the "tail") are always realized, below a load-more row if there is one."""
        self._specs = specs
        self._tailStart = next((i for i, s in enumerate(specs) if s[0] == "n"), len(specs))

    def resetFetch(self):
        self._next = 0  # specs consumed so far
        self._bodyRows = 0  # realized children from the attribute specs (rows before any MoreItem)
        self._tailDone = False  # child-node specs realized
        self.blocked = False  # a MoreItem is waiting for the user

    def nodeAncestors(self):
        out = set()
        p = self
        while p is not None:
            if p.isNode:
                out.add(p.hash)
            p = p.parent
        return out


class NodeItem(BaseItem):
    isNode = True

    def __init__(self, parent, handle, role="root", via=None):
        super(NodeItem, self).__init__(parent)
        self.handle = handle
        self.hash = handle.hashCode()
        self.role = role  # root | shape | deformer | input
        self.via = via  # destination MPlug for input children
        self.typeName = mu.typeName(handle.object())
        self.ctx = None

    def key(self):
        return ("n", self.hash, self.role)

    def alive(self):
        return self.handle.isValid()

    def _childNodes(self, model):
        obj = self.handle.object()
        out = []
        if obj.hasFn(om.MFn.kTransform):
            out.extend((s, "shape", None) for s in mu.shapes(obj))
        if obj.hasFn(om.MFn.kShape):
            chain = mu.deformerChain(obj)
            if model.config.get("deformerOrder") != "stack":
                chain.reverse()
            out.extend((d, "deformer", None) for d in chain)
        attrs = model.config.inputChildAttrs(self.typeName)
        if attrs:
            out.extend((n, "input", dst) for n, dst in mu.inputChildren(obj, attrs))
        return out

    def buildSpecs(self, model):
        if not self.alive():
            return []
        obj = self.handle.object()
        specs = []
        self.ctx = ctx = AttrContext(model, obj, self.typeName)
        fn = om.MFnDependencyNode(obj)
        showAll = model.showAll
        for i in range(fn.attributeCount()):
            attr = fn.attribute(i)
            fa = om.MFnAttribute(attr)
            if not fa.parent.isNull():
                continue
            show, visAll, textAll, dim = ctx.classify(fa.name, False, False, showAll)
            if show:
                specs.append(("a", fa.name, attr, visAll, textAll, dim))

        # A node's own attributes come first, then the nodes under it (shapes, deformers, inputs)
        skip = self.nodeAncestors()
        for child, role, via in self._childNodes(model):
            h = om.MObjectHandle(child)
            if h.hashCode() in skip:
                continue
            specs.append(("n", (h.hashCode(), role), h, role, via))
        return specs

    def makeChild(self, model, spec):
        if spec[0] == "n":
            _, _, h, role, via = spec
            if not h.isValid():
                return None
            return NodeItem(self, h, role, via)
        _, name, attr, visAll, textAll, dim = spec
        plug = om.MFnDependencyNode(self.handle.object()).findPlug(attr, False)
        return PlugItem(self, self.handle, plug, self.ctx, visAll, textAll, dim)


class PlugItem(BaseItem):
    isPlug = True

    def __init__(self, parent, handle, plug, ctx, visAll, textAll, dim):
        super(PlugItem, self).__init__(parent)
        self.handle = handle
        self.plug = plug
        self.ctx = ctx
        self.visAll = visAll
        self.textAll = textAll
        self.dim = dim
        self.kind = mu.plugKind(plug)
        fa = om.MFnAttribute(plug.attribute())
        self.attrName = fa.name
        self.shortAttrName = fa.shortName
        self.dynamic = fa.dynamic
        self.index = plug.logicalIndex() if plug.isElement else None
        self.name = None  # display name cache

    def key(self):
        if self.index is not None:
            return ("e", self.index)
        return ("a", self.attrName)

    def alive(self):
        return self.handle.isValid()

    @property
    def node(self):
        return self.handle.object()

    def path(self):
        return mu.plugPath(self.handle.object(), self.plug)

    def buildSpecs(self, model):
        if not self.alive():
            return []
        if self.kind == "array":
            try:
                indices = self.plug.getExistingArrayAttributeIndices()
            except RuntimeError:
                return []
            keep = self.ctx.aliasElems.get(self.attrName) if (self.ctx.text and not self.textAll) else None
            if keep is not None and self.attrName not in self.ctx.matched:
                return [("e", i, True) for i in indices if i in keep]
            return [("e", i, self.textAll) for i in indices]
        if self.plug.isCompound:
            out = []
            showAll = model.showAll
            for i in range(self.plug.numChildren()):
                name = om.MFnAttribute(self.plug.child(i).attribute()).name
                show, visAll, textAll, dim = self.ctx.classify(name, self.visAll, self.textAll, showAll)
                if show:
                    out.append(("c", name, i, visAll, textAll, dim))
            return out
        return []

    def makeChild(self, model, spec):
        if spec[0] == "e":
            _, idx, textAll = spec
            plug = self.plug.elementByLogicalIndex(idx)
            return PlugItem(self, self.handle, plug, self.ctx, self.visAll, textAll, self.dim)
        _, name, i, visAll, textAll, dim = spec
        return PlugItem(self, self.handle, self.plug.child(i), self.ctx, visAll, textAll, dim)


class MoreItem(BaseItem):
    """Placeholder row shown when a batch stopped early."""

    isMore = True

    def __init__(self, parent, shown, total, timedOut):
        super(MoreItem, self).__init__(parent)
        self.shown = shown
        self.total = total
        self.timedOut = timedOut

    def key(self):
        return ("more",)

    def text(self):
        why = "stopped after the time limit" if self.timedOut else "batch limit reached"
        return "⚠ %d of %d shown (%s). Double-click to load more" % (self.shown, self.total, why)


class VoodooModel(QtCore.QAbstractItemModel):
    def __init__(self, config, parent=None):
        super(VoodooModel, self).__init__(parent)
        self.config = config
        self.root = BaseItem(None)
        self.showAll = bool(config.get("showAll"))
        self.showSources = bool(config.get("showSources"))
        self.filterText = ""
        self.mayaSelected = set()  # node hash codes
        self.nodeItems = defaultdict(list)  # hash -> [NodeItem]
        self._niceNames = {}
        self._icons = {}
        self._colors = {}
        self._brushes = {}
        self._drag = None
        # Painting reads cached cells. Bump _gen whenever a value, name or state may have
        # changed (widget._processPending does this for every scene callback).
        self._gen = 0
        self._colorGen = 0

    # ------------------------------------------------------------ helpers

    def itemFromIndex(self, index):
        if index.isValid():
            return index.internalPointer()
        return self.root

    def indexFor(self, item, column=0):
        if item is None or item is self.root:
            return QtCore.QModelIndex()
        return self.createIndex(item.row, column, item)

    def qcolor(self, name):
        c = self._colors.get(name)
        if c is None:
            c = self._colors[name] = QtGui.QColor(*self.config.color(name))
        return c

    def qbrush(self, name):
        b = self._brushes.get(name)
        if b is None:
            b = self._brushes[name] = QtGui.QBrush(self.qcolor(name))
        return b

    def depthColor(self, depth):
        return self.qcolor("nameColumnAlt" if depth % 2 else "nameColumn")

    def depth(self, item):
        """0 for roots."""
        return item.depth

    def resetColors(self):
        self._colors = {}
        self._brushes = {}
        self._colorGen += 1
        self.invalidate()

    def invalidate(self):
        """Forget every cached cell; the next paint reads values from Maya again."""
        self._gen += 1

    def _register(self, item):
        if item.isNode:
            self.nodeItems[item.hash].append(item)

    def _unregisterTree(self, item):
        stack = [item]
        while stack:
            it = stack.pop()
            if it.isNode:
                items = self.nodeItems.get(it.hash)
                if items is not None:
                    try:
                        items.remove(it)
                    except ValueError:
                        pass
                    if not items:
                        del self.nodeItems[it.hash]
            stack.extend(it.children)

    def watchedNodes(self):
        """{hash: MObjectHandle} for every node with a realized item."""
        return {h: items[0].handle for h, items in self.nodeItems.items() if items and items[0].alive()}

    def _insertChildren(self, parent, items, pos=None):
        if not items:
            return
        first = len(parent.children) if pos is None else pos
        self.beginInsertRows(self.indexFor(parent), first, first + len(items) - 1)
        for it in items:
            it.parent = parent
        parent.children[first:first] = items
        for n in range(first, len(parent.children)):
            parent.children[n].row = n
        self.endInsertRows()
        for it in items:
            self._register(it)

    def _removeChildren(self, parent, first, last):
        self.beginRemoveRows(self.indexFor(parent), first, last)
        removed = parent.children[first : last + 1]
        del parent.children[first : last + 1]
        for n in range(first, len(parent.children)):
            parent.children[n].row = n
        self.endRemoveRows()
        for it in removed:
            self._unregisterTree(it)

    def _removeMore(self, item):
        n = item._bodyRows  # the MoreItem sits between the attributes and the child nodes
        if n < len(item.children) and item.children[n].isMore:
            self._removeChildren(item, n, n)

    # ------------------------------------------------------------ roots

    def rootItems(self):
        return list(self.root.children)

    def addRoots(self, objs):
        have = {c.hash for c in self.root.children}
        new = []
        for obj in objs:
            h = om.MObjectHandle(obj)
            if h.hashCode() in have:
                continue
            have.add(h.hashCode())
            new.append(NodeItem(self.root, h, "root"))
        self._insertChildren(self.root, new)
        return new

    def setRoots(self, objs):
        self.clear()
        return self.addRoots(objs)

    def removeRoots(self, items):
        for it in sorted(set(items), key=lambda i: i.row, reverse=True):
            if it.parent is self.root and it.row < len(self.root.children) and self.root.children[it.row] is it:
                self._removeChildren(self.root, it.row, it.row)

    def clear(self):
        self.beginResetModel()
        for it in self.root.children:
            self._unregisterTree(it)
        self.root.children = []
        self.nodeItems.clear()
        self.endResetModel()

    def rebuildAll(self):
        """Drop every realized child (keeping roots) so filters re-apply."""
        self.beginResetModel()
        self._niceNames = {}
        self.invalidate()  # roots are kept, so their cached cells must go
        for r in self.root.children:
            for c in r.children:
                self._unregisterTree(c)
            r.children = []
            r._specs = None
            r.resetFetch()
        self.endResetModel()

    # ------------------------------------------------------------ lazy loading

    def hasChildren(self, parent=QtCore.QModelIndex()):
        item = self.itemFromIndex(parent)
        if item is self.root:
            return bool(item.children)
        return self.itemHasChildren(item)

    def itemHasChildren(self, item):
        if item.isMore:
            return False
        if item.children:
            return True
        if item._specs is None and item.isPlug and item.kind == "array" and not (item.ctx.text and not item.textAll):
            # The view asks this for every visible row. Counting is much cheaper than
            # listing every index of a big array (weights, inputTarget, ...).
            try:
                return item.plug.numElements() > 0
            except RuntimeError:
                return False
        return bool(item.specs(self))

    def canFetchMore(self, parent):
        item = self.itemFromIndex(parent)
        if item is self.root or item.isMore or item.blocked:
            return False
        return item._next < len(item.specs(self))

    def fetchMore(self, parent):
        item = self.itemFromIndex(parent)
        if item is self.root or item.isMore:
            return
        self._realize(item, self.config.get("fetchBatch"), self.config.get("fetchTimeout"))

    def _realize(self, item, limit, timeout):
        specs = item.specs(self)
        start = item._next
        if start >= len(specs):
            return
        # Views call fetchMore() from inside row insert/remove notifications.
        # Stay blocked until this batch is in so those calls can't run a batch of their own.
        item.blocked = True
        try:
            self._removeMore(item)
            # Attributes, within the batch limits
            end = item._tailStart
            t0 = time.perf_counter()
            new = []
            i = start
            timedOut = False
            while i < end:
                if limit and len(new) >= limit:
                    break
                child = item.makeChild(self, specs[i])
                i += 1
                if child is not None:
                    new.append(child)
                if timeout and (i - start) % 16 == 0 and time.perf_counter() - t0 > timeout:
                    timedOut = i < end
                    break
            self._insertChildren(item, new, item._bodyRows)
            item._bodyRows += len(new)
            if i < end:
                self._insertChildren(item, [MoreItem(item, i, end, timedOut)], item._bodyRows)
            # Child nodes, all of them, the first time only. They stay below the attributes.
            if not item._tailDone:
                item._tailDone = True
                tail = [c for c in (item.makeChild(self, s) for s in specs[end:]) if c is not None]
                self._insertChildren(item, tail)
            item._next = i if i < end else len(specs)
        finally:
            item.blocked = item._next < len(specs)

    def loadMore(self, moreItem, everything=False):
        parent = moreItem.parent
        if parent is None:
            return
        if everything:
            self._realize(parent, None, None)
        else:
            self._realize(parent, self.config.get("fetchBatch"), self.config.get("fetchTimeout"))

    def findChild(self, item, key):
        """Child with this key, realizing the first batch if needed."""
        if not item.children and item is not self.root:
            self.fetchMore(self.indexFor(item))
        for c in item.children:
            if c.key() == key:
                return c
        return None

    # ------------------------------------------------------------ scene changes

    def resync(self, item):
        """Rebuild an item's children if its spec list changed. Returns True if it did."""
        if item._specs is None:
            return False
        new = item.buildSpecs(self)
        if [item.specKey(s) for s in new] == [item.specKey(s) for s in item._specs]:
            return False
        wasFetched = item._next > 0 or item._tailDone
        if item.children:
            self._removeChildren(item, 0, len(item.children) - 1)
        item.setSpecs(new)
        item.resetFetch()
        idx = self.indexFor(item)
        if wasFetched:
            self.fetchMore(idx)
        else:
            self.dataChanged.emit(idx, self.indexFor(item, VALUE_COL))
        return True

    def resyncNodes(self, hashes):
        """Re-check structure for nodes whose connections or attributes changed."""
        todo = []
        seen = set()

        def add(it):
            if id(it) not in seen:
                seen.add(id(it))
                todo.append(it)

        for h in hashes:
            for item in list(self.nodeItems.get(h, [])):
                add(item)
                if item.parent is not None and item.parent.isNode:
                    add(item.parent)  # deformer chains and input lists live on the parent
                stack = list(item.children)
                while stack:
                    c = stack.pop()
                    if c.isPlug:
                        if c.kind == "array":
                            add(c)
                        stack.extend(c.children)
        for item in todo:
            if self._attached(item) and item.alive():
                self.resync(item)

    def _attached(self, item):
        p = item.parent
        while p is not None:
            if item.row >= len(p.children) or p.children[item.row] is not item:
                return False
            item, p = p, p.parent
        return item is self.root

    def pruneDead(self):
        """Remove items whose node was deleted."""
        dead = [it for items in self.nodeItems.values() for it in items if not it.alive()]
        for it in dead:
            if self._attached(it):
                self._removeChildren(it.parent, it.row, it.row)
        for h in [h for h, items in self.nodeItems.items() if not items]:
            del self.nodeItems[h]

    def setMayaSelected(self, hashes):
        """Returns True if the set changed."""
        hashes = set(hashes)
        if hashes == self.mayaSelected:
            return False
        self.mayaSelected = hashes
        return True

    # ------------------------------------------------------------ display

    def plugName(self, item):
        try:
            alias = om.MFnDependencyNode(item.node).plugsAlias(item.plug)
        except RuntimeError:
            alias = ""
        if alias:
            return alias
        if item.name is None:
            if item.index is not None:
                item.name = "[%d]" % item.index
            else:
                mode = self.config.get("nameMode")
                if mode == "long":
                    item.name = item.attrName
                elif mode == "short":
                    item.name = item.shortAttrName
                else:
                    item.name = self._niceName(item)
        return item.name

    def _niceName(self, item):
        parentNode = item.parent
        while parentNode is not None and not parentNode.isNode:
            parentNode = parentNode.parent
        nodeType = parentNode.typeName if parentNode is not None else ""
        key = (nodeType, item.attrName, item.dynamic and item.handle.hashCode())
        name = self._niceNames.get(key)
        if name is None:
            try:
                name = cmds.attributeQuery(item.attrName, node=mu.nodePath(item.node), niceName=True)
            except RuntimeError:
                name = item.attrName
            self._niceNames[key] = name
        return name

    def ownerNode(self, item):
        p = item
        while p is not None and not p.isNode:
            p = p.parent
        return p

    def formatSource(self, item, src):
        srcNode = src.node()
        owner = self.ownerNode(item)
        rule = self.config.findRule(owner.typeName, mu.attrChain(item.plug)) if owner else None
        name = mu.nodeName(srcNode)
        if rule and mu.matchesRule(self.config, src, rule):
            return name
        return name + "." + src.partialName(False, True, True, False, False, True)

    def plugValueText(self, item):
        plug = item.plug
        kind = item.kind
        src = mu.realSource(plug)
        simple = kind in mu.SIMPLE_KINDS
        if src is not None and (not simple or self.showSources):
            return self.formatSource(item, src)
        prec = self.config.get("precision")
        if simple:
            return mu.formatValue(plug, kind, mu.readValue(plug, kind), prec)
        if kind == "compound":
            n = plug.numChildren()
            if n <= 4:
                parts = []
                for i in range(n):
                    c = plug.child(i)
                    ck = mu.plugKind(c)
                    if ck not in mu.NUMERIC_KINDS and ck != "bool":
                        return ""
                    parts.append(mu.formatValue(c, ck, mu.readValue(c, ck), prec))
                return ", ".join(parts)
            return ""
        if kind == "array":
            return "[%d]" % plug.numElements()
        return ""

    def plugStateOf(self, item):
        return mu.plugState(item.plug, mu.realSource(item.plug))

    def isSettable(self, item):
        if not item.isPlug or item.kind not in mu.SIMPLE_KINDS or not item.alive():
            return False
        if item.plug.isLocked:
            return False
        state = self.plugStateOf(item)
        return state in (None, "keyed")

    def editGroup(self, item):
        """Items in the same group can share one editor: the same text means the same thing."""
        if item.kind in FLOAT_KINDS:
            return "float"
        if item.kind == "enum":
            return ("enum", tuple(mu.enumFields(item.plug.attribute())))
        return item.kind

    def isMatrixEditable(self, item):
        if not (item.isPlug and item.kind == "matrix" and item.alive()) or item.plug.isLocked:
            return False
        return mu.directSource(item.plug) is None and om.MFnAttribute(item.plug.attribute()).writable

    def nodeIcon(self, typeName):
        icon = self._icons.get(typeName)
        if icon is None:
            icon = QtGui.QIcon()
            if QtGui.QGuiApplication.instance() is not None:
                for path in (":/out_%s.png" % typeName, ":/%s.svg" % typeName):
                    pm = QtGui.QPixmap(path)
                    if not pm.isNull():
                        icon = QtGui.QIcon(pm)
                        break
            self._icons[typeName] = icon
        return icon

    def _backgrounds(self, item):
        bg = item._bg
        if bg is None or bg[0] != self._colorGen:
            own = self._nameBackground(item)
            p = item.parent
            stripes = (self._backgrounds(p)[2] if p is not None and p is not self.root else ()) + (own,)
            bg = item._bg = (self._colorGen, own, stripes)
        return bg

    def nameBackground(self, item):
        """Depth colour, lightly tinted by item type (plain attributes stay untinted)."""
        return self._backgrounds(item)[1]

    def branchColors(self, item):
        """Name backgrounds from the root down to `item`, one per indentation step."""
        return self._backgrounds(item)[2]

    def _nameBackground(self, item):
        base = self.depthColor(item.depth)
        if item.isNode:
            tint = self.qcolor("tintNode")
        elif item.isPlug and item.kind in ("array", "compound"):
            tint = self.qcolor("tint" + item.kind.capitalize())
        else:
            return base
        a = tint.alphaF()  # the tint's alpha is its strength
        return QtGui.QColor.fromRgbF(
            base.redF() + (tint.redF() - base.redF()) * a,
            base.greenF() + (tint.greenF() - base.greenF()) * a,
            base.blueF() + (tint.blueF() - base.blueF()) * a,
        )

    def _tooltip(self, item):
        if item.isNode:
            lines = ["%s (%s)" % (mu.nodePath(item.handle.object()), item.typeName)]
            if item.via is not None:
                try:
                    lines.append("connected into %s" % item.via.partialName(True, True, True, False, True, True))
                except RuntimeError:
                    pass
            return "\n".join(lines)
        lines = [item.path(), "type: %s" % item.kind]
        src = mu.directSource(item.plug)
        if src is not None:
            lines.append("input: %s" % src.partialName(True, True, True, False, True, True))
        state = self.plugStateOf(item)
        if state:
            lines.append("state: %s" % state)
        if item.kind == "matrix":
            m = mu.readMatrix(item.path())
            if m:
                prec = self.config.get("precision")
                cells = [mu.formatValue(None, "float", v, prec) for v in m]
                w = max(len(c) for c in cells)
                lines.append("")
                lines.extend("  ".join(c.rjust(w) for c in cells[r * 4 : r * 4 + 4]) for r in range(4))
                return "<pre>%s</pre>" % html.escape("\n".join(lines))  # monospace keeps columns aligned
        return "\n".join(lines)

    # ------------------------------------------------------------ paint cache

    def _cellSlots(self, item):
        c = item._cells
        if c is None or c[0] != self._gen:
            c = item._cells = [self._gen, None, None, None]
        return c

    def cell(self, item, col):
        """(text, foreground QColor or None, bold, icon or None, alignRight, state) for painting.

        Cached until invalidate(), so scrolling and selection repaints don't touch Maya.
        """
        c = self._cellSlots(item)
        info = c[col + 1]
        if info is None:
            info = c[col + 1] = self._cellInfo(item, col)
        return info

    def cachedSettable(self, item):
        c = self._cellSlots(item)
        if c[3] is None:
            c[3] = self.isSettable(item)
        return c[3]

    def _cellInfo(self, item, col):
        if item.isMore:
            return (item.text() if col == NAME_COL else "", self.qcolor("warningText"), False, None, False, None)
        if not item.alive():
            return ("<deleted>" if col == NAME_COL else "", None, False, None, False, None)
        try:
            if item.isNode:
                bold = item.role in ("root", "shape")
                if col == NAME_COL:
                    icon = self.nodeIcon(item.typeName)
                    return (mu.nodeName(item.handle.object()), None, bold, None if icon.isNull() else icon, False, None)
                return (item.typeName, self.qcolor("dimText"), bold, None, False, None)
            if col == NAME_COL:
                fg = self.qcolor("dimText") if item.dim else None
                return (self.plugName(item), fg, False, None, bool(self.config.get("rightAlignNames")), None)
            fg = self.qcolor("dimText") if (item.dim or item.kind not in mu.SIMPLE_KINDS) else None
            return (self.plugValueText(item), fg, False, None, False, self.plugStateOf(item))
        except RuntimeError:
            return ("", None, False, None, False, None)

    # ------------------------------------------------------------ Qt model API

    def index(self, row, column, parent=QtCore.QModelIndex()):
        item = self.itemFromIndex(parent)
        if 0 <= row < len(item.children) and 0 <= column < 2:
            return self.createIndex(row, column, item.children[row])
        return QtCore.QModelIndex()

    def parent(self, index):
        if not index.isValid():
            return QtCore.QModelIndex()
        p = index.internalPointer().parent
        if p is None or p is self.root:
            return QtCore.QModelIndex()
        return self.createIndex(p.row, 0, p)

    def rowCount(self, parent=QtCore.QModelIndex()):
        if parent.isValid() and parent.column() != 0:
            return 0
        return len(self.itemFromIndex(parent).children)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 2

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ("Channel", "Value")[section]
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.NoItemFlags
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        item = index.internalPointer()
        if index.column() == VALUE_COL and item.isPlug and self.cachedSettable(item):
            f |= Qt.ItemIsEditable
        return f

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        item = index.internalPointer()
        col = index.column()

        if item.isMore:
            if col == NAME_COL and role == Qt.DisplayRole:
                return item.text()
            if role == Qt.ForegroundRole:
                return QtGui.QBrush(self.qcolor("warningText"))
            if role == Qt.ToolTipRole:
                return "Double-click to load the next batch.\nRight-click for Load All."
            return None

        if not item.alive():
            return "<deleted>" if (role == Qt.DisplayRole and col == NAME_COL) else None

        try:
            if item.isNode:
                return self._nodeData(item, col, role)
            return self._plugData(item, col, role)
        except RuntimeError:
            return None

    def _nodeData(self, item, col, role):
        if role == Qt.DisplayRole:
            if col == NAME_COL:
                return mu.nodeName(item.handle.object())
            return item.typeName
        if role == Qt.FontRole:
            f = QtGui.QFont()
            f.setBold(item.role in ("root", "shape"))
            return f
        if role == Qt.ForegroundRole and col == VALUE_COL:
            return QtGui.QBrush(self.qcolor("dimText"))
        if role == Qt.DecorationRole and col == NAME_COL:
            return self.nodeIcon(item.typeName)
        if role == MayaSelectedRole:
            return item.hash in self.mayaSelected
        if role == Qt.ToolTipRole:
            return self._tooltip(item)
        return None

    def _plugData(self, item, col, role):
        if role == Qt.DisplayRole:
            if col == NAME_COL:
                return self.plugName(item)
            return self.plugValueText(item)
        if role == Qt.EditRole and col == VALUE_COL:
            return mu.formatValue(item.plug, item.kind, mu.readValue(item.plug, item.kind), self.config.get("precision"))
        if role == StateRole and col == VALUE_COL:
            return self.plugStateOf(item)
        if role == Qt.ForegroundRole and (item.dim or (col == VALUE_COL and item.kind not in mu.SIMPLE_KINDS)):
            return QtGui.QBrush(self.qcolor("dimText"))
        if role == Qt.TextAlignmentRole and col == NAME_COL and self.config.get("rightAlignNames"):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.ToolTipRole:
            return self._tooltip(item)
        return None

    # ------------------------------------------------------------ edits

    def setPlugValues(self, items, text):
        """Apply typed input to every item (relative ops are per channel). Returns errors."""
        errors = []
        with mu.undoChunk("VoodooBox Set Value"):
            for it in items:
                if not self.isSettable(it):
                    continue
                try:
                    current = mu.readValue(it.plug, it.kind)
                    value = mu.parseInput(text, it.kind, it.plug, current)
                    mu.setValue(it.path(), it.kind, value)
                except (ValueError, RuntimeError, ZeroDivisionError) as e:
                    errors.append("%s: %s" % (it.path(), e))
        return errors

    def beginDrag(self, items):
        """Remember start values for a middle-drag. Returns the number of draggable plugs."""
        self._drag = []
        for it in items:
            if not (it.isPlug and it.kind in DRAG_KINDS and self.isSettable(it)):
                continue
            v = mu.readValue(it.plug, it.kind)
            if v is None:
                continue
            steps = None
            if it.kind == "enum":
                # Drag through the field list, so gaps in enum values are skipped.
                steps = [f for f, _ in mu.enumFields(it.plug.attribute())]
                if v not in steps:
                    continue
                v, limits = steps.index(v), (0, len(steps) - 1)
            elif it.kind == "bool":
                v, limits = int(v), (0, 1)
            else:
                limits = mu.dragRange(it.plug, it.kind, v)
            # [path, start, (lo, hi), enum steps, rounds to int, bool, last value set]
            self._drag.append([it.path(), v, limits, steps, it.kind in ("int", "bool", "enum"), it.kind == "bool", None])
        return len(self._drag)

    def updateDrag(self, delta):
        """Returns True if any channel changed."""
        changed = False
        for entry in self._drag or []:
            path, base, (lo, hi), steps, rounds, isBool, last = entry
            v = base + delta
            if lo is not None and v < lo:
                v = lo
            if hi is not None and v > hi:
                v = hi
            if rounds:
                v = int(math.floor(v + 0.5))
                if steps is not None:
                    v = steps[v]
                elif isBool:
                    v = bool(v)
            if v == last:
                continue  # clamped, or an int/enum still between steps: skip the setAttr
            entry[6] = v
            changed = True
            try:
                cmds.setAttr(path, v)
            except RuntimeError:
                pass
        return changed

    def endDrag(self):
        self._drag = None
