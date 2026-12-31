######################################################################
##        Copyright (c) 2020 Carsten Wulff Software, Norway 
## ###################################################################
## Created       : wulff at 2020-3-14
## ###################################################################
##  The MIT License (MIT)
## 
##  Permission is hereby granted, free of charge, to any person obtaining a copy
##  of this software and associated documentation files (the "Software"), to deal
##  in the Software without restriction, including without limitation the rights
##  to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
##  copies of the Software, and to permit persons to whom the Software is
##  furnished to do so, subject to the following conditions:
## 
##  The above copyright notice and this permission notice shall be included in all
##  copies or substantial portions of the Software.
## 
##  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
##  IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
##  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
##  AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
##  LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
##  OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
##  SOFTWARE.
##  
######################################################################

from .rect import Rect
from .cell import Cell
from .port import Port
from .rules import Rules
from .instance import Instance
from .text import Text
from .graph import Graph
from .routering import RouteRing
from .routegroup import RouteGroup
from .guard import Guard
from .cut import Cut
from .layer import Layer
import cicspi as spi
import math
import re
import logging
import sys
import inspect
from collections import defaultdict



def readJsonChildren(parent, o):
    """Rebuild a cell's children from its .cic form.

    SHARED, because more than one thing has children. It lived inside
    LayoutCell.fromJson, so a Path -- which is a Route, which is a Cell,
    and not a LayoutCell -- read its own metal through Cell.fromJson,
    which reads no children at all. Measured: LELO_TEMP_BIAS came back
    19 shapes short once Path stopped being read as a LayoutCell, and
    the connectivity check still called its LPI loop open.
    """
    from .path import Path
    for child in o.get("children") or []:

        c = None
        cl = child["class"]
        if(cl == "Rect"):
            c = Rect()
        elif(cl == "Port"):
            c  = Port()
        elif(cl == "Text"):
            c  = Text()
        elif(cl == "Instance"):
            #- a placed cut serializes as an Instance -- ciccreator has
            #- no other class for it -- so cut-ness is recovered from
            #- the cell it places, the same test Cut::isACut uses
            if str(child.get("cell", "")).startswith("cut_"):
                from .instancecut import InstanceCut
                c = InstanceCut()
            else:
                c  = Instance()
        elif(cl == "InstanceCut"):
            from .instancecut import InstanceCut
            c = InstanceCut()
        elif(cl == "Path"):
            #- a `~` story rebuilds as a Path, steps and all, so a
            #- tool reading the .cic sees the reasoning and not
            #- only the metal it produced
            from .path import Path
            c = Path("", "")
        elif(cl in ("Cell", "cIcCore::Cell")):
            #- Cell::cellFromJson: a plain Cell stays a plain Cell and
            #- writes back cIcCore::Cell
            c = Cell()
        elif(cl in ("Route", "RouteRing", "ChannelRoute", "Guard", "OrthogonalLayerRoute", "cIcCore::Route", "cIcCore::RouteRing", "cIcCore::Guard", "cIcCore::LayoutCell")):
            #- LayoutCell::cellFromJson reads ALL of these back as a
            #- LayoutCell, so a round-tripped library file says
            #- cIcCore::LayoutCell where it once said Route -- the
            #- reference does exactly this, and matching it means
            #- matching the mutation too
            c = LayoutCell()
        else:
            parent.log.warning(f"Unkown class {cl}")

        if(c is not None):
            c.design = parent.design
            c.fromJson(child)
            # Add instances to node graph after loading from JSON
            if(cl == "Instance" and hasattr(parent, "addToNodeGraph")):
                parent.addToNodeGraph(c)
            parent.add(c)



class _PortRect:
    "a rect that answers like a port"
    def __init__(self, r):
        self.r = r

    def get(self, layer=None):
        return self.r.getCopy() if layer in (None, self.r.layer) else None


class LayoutCell(Cell):

    def __init__(self):
        super().__init__()
        #self.rules = rules
        self.altenateGroup = False
        self.alternateGroup = False
        self.noPowerRoute = False
        #- let a cell share a row with the cell below, see _shareRow
        self.overlapCells = False
        #- {instance name: angle}, for place()
        self.placeAngles = {}
        self.useHalfHeight = False
        self.graph = None
        self._placeHorizontal = False
        self.nodeGraph = dict()
        self.nodeGraphList = list()
        self.um = 10000
        self.cellgroups = []
        self.guiHierarchy = []
        self.log = logging.getLogger("LayoutCell")
        self.dummyCounter = 0
        self.routeKeepouts = defaultdict(list)
        rules = Rules.getInstance()
        if(rules is not None and rules.hasRules()):
            space =rules.get("CELL","space")
            self.place_groupbreak = [100]
            self.place_xspace = [space]
            self.place_yspace = [space]



    #- Terminal order of a four terminal device in the netlist: D G S B.
    DEVICE_TERMINALS = ("D", "G", "S", "B")

    def _diodeVariant(self, cktInst):
        """The diode-connected twin of this device's cell, if it applies.

        A library can carry a variant that ties drain to gate inside the
        cell, named by suffixing ``D``. In a library built for it that
        tie is a single pattern column the cell already had spare: no
        via, no routing layer, nothing outside the abutment box. When
        the netlist shorts a device's gate to its own drain and such a
        cell exists, it is strictly better than anything drawn at
        assembly time, so take it.

        Returns None when the device is not diode connected, when no
        such cell exists, or when the netlist does not give four
        terminals in the expected order — this is a substitution, and a
        substitution that is not certain should not happen.
        """
        #- A design may decline the substitution. It buys a free tie --
        #- one character of M1, no via, nothing to route -- at the cost
        #- of a layout cell that is not the schematic cell, and that
        #- difference is only invisible while LVS is run at the top. Put
        #- the same cell on both sides, as a per-stack flow does, and it
        #- has to be compared against itself: layout 2 devices / 3 nets
        #- against schematic 1 / 4, because the tie is in the M1 pattern
        #- and not in the netlist.
        #-
        #- Off, the gate-to-drain connection becomes a route like any
        #- other -- and a short, local, stack-internal one.
        if not getattr(self, "useDiodeVariant", True):
            return None
        name = getattr(cktInst, "subcktName", "")
        if not name or name.endswith("D"):
            return None
        nodes = getattr(cktInst, "nodes", None) or getattr(cktInst, "pins", None)
        if not nodes or len(nodes) != len(self.DEVICE_TERMINALS):
            return None
        if nodes[0] != nodes[1]:
            return None
        candidate = name + "D"
        if self.parent.getLayoutCell(candidate) is None:
            return None
        self.log.info(
            f"{cktInst.name}: {nodes[0]} on both D and G, using {candidate}")
        return candidate

    def addInstance(self,cktInst,x:int,y:int):
        self.log.info(f"addInstance(cktInst={cktInst.name if cktInst else None}, cellName={cktInst.subcktName} x={x}, y={y})")

        if(cktInst is None):
            return None

        i = Instance()
        subcktName = self._diodeVariant(cktInst) or cktInst.subcktName
        layoutCell = self.parent.getLayoutCell(subcktName)
        if layoutCell is None and hasattr(self.parent, "generatePrimitiveLayout"):
            layoutCell = self.parent.generatePrimitiveLayout(cktInst.subcktName, cktInst)
        if layoutCell is None:
            #- Instance::setCell: an unknown cell WARNS and places an
            #- empty zero-size cell -- a netlist may name cells the
            #- object files never define, and the reference builds the
            #- rest of the layout around the hole rather than dying.
            self.log.warning(f"Could not find cell {cktInst.subcktName} in {self.name}")
            from .cell import Cell as _Cell
            layoutCell = _Cell()
            missingCell = True
        else:
            missingCell = False
        i.cell = layoutCell.name
        #- The name the SCHEMATIC uses, which is not always the layout
        #- cell: a diode connected device is placed as the D variant,
        #- and the netlist knows nothing of that substitution. Anything
        #- generating a netlist from placed instances has to use this,
        #- or it writes a layout-only cell into a schematic -- which is
        #- what puts a layout-only diode variant into a generated stack
        #- netlist and makes it fail LVS against a schematic that has no
        #- such cell.
        i.schematicCell = getattr(cktInst, "subcktName", "") or layoutCell.name
        i.layoutcell = layoutCell
        i.libpath = layoutCell.libpath
        #- the .mag on disk still starts at the cell's load origin;
        #- the model was normalised to (0,0) at load, and the painted
        #- reference needs the negated origin to land the disk
        #- geometry on the model (magicdesign.MagicFile.loadLayoutCell)
        sx, sy = getattr(layoutCell, "libshift", (0, 0))
        i.xcell = -int(sx)
        i.ycell = -int(sy)
        i.setSubcktInstance(cktInst)
        if missingCell:
            #- Instance::setCell left the name EMPTY for an unknown
            #- cell, and setSubcktInstance never touches it; ours does
            i.name = ""

        self.add(i)
        i.moveTo(x,y)
        #- the instance carries its schematic name as a Text at its
        #- centre -- that is how a viewer, and magic's labels, know
        #- which placement this is (C++ addInstance does the same)
        t = Text(cktInst.name)
        t.moveTo(int(x + i.width() / 2), int(y + i.height() / 2))
        i.add(t)
        self.addToNodeGraph(i)
        i.updateBoundingRect()
        return i

    def addPhysicalInstance(self, cellName: str, instanceName: str, x: int, y: int):
        layoutCell = self.parent.getLayoutCell(cellName)
        if layoutCell is None:
            self.log.warning(f"Could not find physical-only layoutcell {cellName}")
            return None

        i = Instance()
        i.cell = layoutCell.name
        i.layoutcell = layoutCell
        i.libpath = layoutCell.libpath
        i.instanceName = instanceName
        i.name = layoutCell.name
        i.physicalOnly = True
        self.add(i)
        i.moveTo(x, y)
        i.updateBoundingRect()
        return i

    def makeCellGroup(self, name: str):
        from .cellgroup import CellGroup
        group = CellGroup(self, name)
        self.cellgroups.append(group)
        self.add(group)
        return group

    def detachPlacementChild(self, target, keepParent=None):
        """Remove ``target`` from the placement tree before re-parenting it."""
        if target is None:
            return False

        def remove_from(parent):
            removed = False
            children = getattr(parent, "children", [])
            if parent is not keepParent and target in children:
                children.remove(target)
                removed = True
            routes = getattr(parent, "routes", [])
            if parent is not keepParent and target in routes:
                routes.remove(target)
            if removed:
                try:
                    parent.updateBoundingRect()
                except Exception:
                    pass
                return True
            for child in list(children):
                if child is None or child is target:
                    continue
                if child.isInstance() or child.isCut():
                    continue
                if hasattr(child, "children") and remove_from(child):
                    return True
            return False

        return remove_from(self)

    def iterJsonChildren(self):
        """Yield flat physical children for legacy .cic JSON readers.

        A group is TRANSPARENT here: the reader wants the geometry, so a
        group yields what is inside it and not itself.

        ISINSTANCE, NOT THE CLASS NAME. This matched
        {"CellGroup", "StackGroup", "RouteBundle"} by name, and then a
        declared subcell class became the group -- `class p_cc(Stack)`
        is a StackGroup whose `__class__.__name__` is "p_cc". Every one
        of those fell through as an ordinary child, and a group's own
        toJson is a DESCRIPTOR: bbox, ports, and its members BY NAME. So
        the group went into the file as a stub and everything inside it
        went nowhere. Measured on LELOTEMP_BIAS_IBP: all eleven subcells
        wrote zero Instance children, 74 instances missing from the
        .cic, and the reader dropped the stubs too ("Unkown class
        StackGroup") -- which is what emptied the GUI's hierarchy.
        """
        from .cellgroup import CellGroup, RouteBundle
        seen = set()

        def visit(children):
            for child in children:
                if child is None:
                    continue
                if isinstance(child, (CellGroup, RouteBundle)):
                    yield from visit(getattr(child, "children", []))
                    continue
                oid = id(child)
                if oid in seen:
                    continue
                seen.add(oid)
                yield child

        yield from visit(getattr(self, "children", []))

    def iterPlacementChildren(self):
        """Yield placement tree children once, including logical cellgroups.

        Cellgroups are currently stored as a side table while the same member
        instances also remain in ``children``. The de-duplicating traversal lets
        callers become hierarchy-aware before ownership is moved fully under
        the groups.
        """
        seen = set()
        stack = list(getattr(self, "children", []))
        for group in getattr(self, "cellgroups", []):
            if group is not None:
                stack.append(group)

        while stack:
            child = stack.pop(0)
            if child is None:
                continue
            oid = id(child)
            if oid in seen:
                continue
            seen.add(oid)
            yield child

            if child.isInstance() or child.isCut():
                continue
            if hasattr(child, "children"):
                stack[0:0] = list(child.children)

    def iterInstances(self, regex="", by="instanceName", includeCuts=False):
        for child in self.iterPlacementChildren():
            if child is None:
                continue
            if not (child.isInstance() or (includeCuts and child.isCut())):
                continue
            if regex:
                value = getattr(child, by, "")
                if not re.search(regex, value):
                    continue
            yield child

    def _searchChildren(self):
        """Flatten cellgroup-owned instances into the search space so
        path-style ``findAllRectangles`` lookups (e.g. ``"xn_diode1:D"``)
        resolve under single-ownership where instances live in
        ``stack.children`` rather than directly in ``layout.children``.
        """
        return list(self.iterPlacementChildren())

    def addToNodeGraph(self,inst):

        if (inst is None): return

        allp = inst.allports
        keys = inst.allPortNames

        for s in keys:
            if s in allp:
                for p in allp[s]:
                    if(p is None): continue
                    if(p.name in self.nodeGraph):
                        self.nodeGraph[p.name].append(p)
                    else:
                        g = Graph()
                        g.name = p.name
                        g.append(p)
                        self.nodeGraphList.append(p.name)
                        self.nodeGraph[p.name] = g

    def _access_rect_key(self, rect):
        return (rect.layer, rect.x1, rect.y1, rect.x2, rect.y2)

    def _instance_matches_route_scope(self, inst, includeInstances="", excludeInstances=""):
        instance_name = getattr(inst, "instanceName", "")
        cell_name = getattr(inst, "name", "")
        if excludeInstances and (re.search(excludeInstances, instance_name) or re.search(excludeInstances, cell_name)):
            return False
        if includeInstances and not (re.search(includeInstances, instance_name) or re.search(includeInstances, cell_name)):
            return False
        return True

    def _directNodeAccessRects(self, net, layer, includeInstances="", excludeInstances="", skipInstances=None, anymetal=False):
        graph = self.nodeGraph.get(net)
        if graph is None:
            return []
        skip = set(skipInstances or [])
        rects = []
        seen = set()
        for port in getattr(graph, "ports", []):
            inst = getattr(port, "parent", None)
            if inst is None or not inst.isInstance():
                continue
            instance_name = getattr(inst, "instanceName", "")
            if instance_name in skip:
                continue
            if not self._instance_matches_route_scope(inst, includeInstances=includeInstances, excludeInstances=excludeInstances):
                continue

            from .route import Route
            compat = Route.compat == "ciccreator"
            rr = None
            if hasattr(port, "get"):
                if compat:
                    #- Graph::getRectangles: a port with no rect on the
                    #- asked layer answers with its route-layer rect,
                    #- and EVERY port answers -- two pins on the same
                    #- strap are two rects, which is what routeVertical
                    #- spans
                    rr = port.get(layer)
                    if rr is None:
                        rr = port.get()
                else:
                    rr = port.get(layer) if layer else port.get()

            if rr is None:
                continue
            if not compat:
                key = self._access_rect_key(rr)
                if key in seen:
                    continue
                seen.add(key)
            rects.append(rr)
        return rects

    def _groupNodeAccessRects(self, net, layer, includeGroups="", options=""):
        rects = []
        suppressed = set()
        seen = set()
        for group in getattr(self, "cellgroups", []):
            if group is None:
                continue
            if includeGroups and not re.search(includeGroups, getattr(group, "name", "")):
                continue
            # Only suppress member pins when the group owns internal routing
            # for the net (route_bundles / direct / diode / dummy). With no
            # internal routing the boundary port is just one rep pin; keeping
            # the other member pins lets the parent route tie them all.
            group_routes = set()
            for stack in getattr(group, "stacks", []):
                if hasattr(stack, "routedNets"):
                    group_routes.update(stack.routedNets())
            if hasattr(group, "routedNets"):
                group_routes.update(group.routedNets())
            if hasattr(group, "_boundary_nets") and net in group._boundary_nets() and net in group_routes:
                suppressed.update(group.memberNames())
            for port in group.exportBoundaryPorts(layer=layer, options=options):
                if getattr(port, "name", "") != net:
                    continue
                rr = port.get(layer)
                if rr is None:
                    continue
                key = self._access_rect_key(rr)
                if key in seen:
                    continue
                seen.add(key)
                rects.append(rr)
        return rects, suppressed

    def getNodeAccessRects(self, net, layer, includeInstances="", excludeInstances="", includeGroups="", anymetal=False, options=""):
        rects = []
        suppressed = set()
        if not includeInstances:
            group_rects, suppressed = self._groupNodeAccessRects(net, layer, includeGroups=includeGroups, options=options)
            rects.extend(group_rects)
        rects.extend(
            self._directNodeAccessRects(
                net,
                layer,
                includeInstances=includeInstances,
                excludeInstances=excludeInstances,
                skipInstances=suppressed,
                anymetal=anymetal,
            )
        )
        #- the reference keeps duplicates: two pins on the same metal
        #- (a shared D/S strap) are two rects, and routeVertical NEEDS
        #- both -- one becomes the start, one the stop, and the strap
        #- between them is real geometry. Dedup only in cicpy's own
        #- flow, where the router treats the list as a set.
        from .route import Route
        if Route.compat == "ciccreator":
            return rects
        out = []
        seen = set()
        for rect in rects:
            key = self._access_rect_key(rect)
            if key in seen:
                continue
            seen.add(key)
            out.append(rect)
        return out

    def toJson(self):
        o = super().toJson()
        #- same dedup as Cell.toJson: a plain rect painted N times over
        #- itself is written once, matching the C++ writer
        oc = []
        printed = set()
        for child in self.iterJsonChildren():
            if child.__class__.__name__ == "Rect":
                rid = (child.layer, child.x1, child.y1, child.x2, child.y2)
                if rid in printed:
                    continue
                printed.add(rid)
            oc.append(child.toJson())
        o["children"] = oc
        o["useHalfHeight"] = self.useHalfHeight
        o["alternateGroup"] = self.alternateGroup
        o["noPowerRoute"] = self.noPowerRoute
        if self.cellgroups:
            o["cellgroups"] = [g.toJson() for g in self.cellgroups if g is not None]
        elif self.guiHierarchy:
            o["cellgroups"] = self.guiHierarchy
        return o

    def getInstancesByName(self,regex):
        data = list()
        for c in self.iterInstances(regex, by="name"):
            data.append(c)
        return data

    def getSortedInstancesByInstanceName(self,regex):
        data = list()
        for c in self.iterInstances(regex, by="instanceName"):
            data.append(c)
        if(len(data) == 0):
            raise ValueError(f"Missing instance {regex}")

        data = sorted(data, key=lambda item: item.instanceName)

        return data

    def getSortedInstancesByGroupName(self, groupName, excludeInstances=""):
        data = list()
        for c in self.iterInstances():
            instance_name = getattr(c, "instanceName", "")
            if excludeInstances != "" and (
                re.search(excludeInstances, instance_name) or re.search(excludeInstances, getattr(c, "name", ""))
            ):
                continue
            if self._instanceGroupName(c) == groupName:
                data.append(c)
        if(len(data) == 0):
            raise ValueError(f"Missing group {groupName}")

        data = sorted(data, key=lambda item: self._naturalInstanceNameKey(item.instanceName))

        return data

    def _instanceGroupName(self, inst):
        group = getattr(inst, "groupName", "")
        if group:
            return group
        name = getattr(inst, "instanceName", "")
        m = re.search(r"^(x\D+)", name, re.I)
        if m is not None:
            return m.groups(0)[0]
        return ""

    def _naturalInstanceNameKey(self, name):
        return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]

    def getOccupiedRectangles(self, layer: str, excludeInstances: str = "", ignoreNet: str = "", includeBoundaries: bool = False):
        rects = []
        for child in self.iterPlacementChildren():
            if child is None:
                continue

            if child.isInstance():
                instanceName = getattr(child, "instanceName", "")
                if excludeInstances != "" and (re.search(excludeInstances, instanceName) or re.search(excludeInstances, getattr(child, "name", ""))):
                    continue
                if includeBoundaries:
                    rr = child.calcBoundingRect().getCopy(layer)
                    rr.parent = child
                    rects.append(rr)
                rects.extend(child.getOccupiedRectangles(layer))
                continue

            if child.isRect():
                if child.layer != layer:
                    continue
                if ignoreNet != "" and getattr(child, "net", "") == ignoreNet:
                    continue
                rects.append(child.getCopy())
                continue

        return rects

    def addRouteKeepoutRect(self, layer, rect, margin=0, name=""):
        self.log.info(
            f"addRouteKeepoutRect(layer={layer}, margin={margin}, name={name}, rect={None if rect is None else rect.layer})"
        )
        if rect is None:
            return None
        rr = rect.getCopy(layer) if layer else rect.getCopy()
        if margin:
            rr.adjust(-margin, -margin, margin, margin)
        rr.keepoutName = name or f"keepout_{layer}_{len(self.routeKeepouts[layer])}"
        rr.keepoutLayer = layer or rr.layer
        self.routeKeepouts[rr.keepoutLayer].append(rr)
        return rr

    def getRouteKeepouts(self, layer, keepoutFilter=""):
        rects = []
        for rr in self.routeKeepouts.get(layer, []):
            if keepoutFilter and not re.search(keepoutFilter, getattr(rr, "keepoutName", "")):
                continue
            rects.append(rr.getCopy())
        return rects

    def getInstancesByCellname(self,regex):
        data = list()
        for c in self.iterInstances(regex, by="cell"):
            data.append(c)
        return data

    def _normalizeLayerName(self, layer_name):
        rules = Rules.getInstance()
        if rules is None or layer_name is None:
            return layer_name
        if layer_name in rules.layers:
            return rules.layers[layer_name].name
        if hasattr(rules, "alias") and layer_name in rules.alias:
            return rules.alias[layer_name].name
        return layer_name

    def _rectsTouchOrOverlap(self, rect1, rect2):
        if rect1 is None or rect2 is None:
            return False
        if rect1.x2 < rect2.x1 or rect2.x2 < rect1.x1:
            return False
        if rect1.y2 < rect2.y1 or rect2.y2 < rect1.y1:
            return False
        return True

    def _layersDirectlyConnect(self, layer1, layer2):
        #- a pure question about the TECHNOLOGY, asked once per pair of
        #- rects by the connectivity flood -- 3.5 million times on
        #- LELOTEMP_CMP, for the handful of distinct answers a .tech
        #- file has. Cached on the Rules instance, so a new technology
        #- gets a new cache and there is nothing to invalidate.
        rules = Rules.getInstance()
        if rules is not None:
            cache = getattr(rules, "_layer_connect_cache", None)
            if cache is None:
                cache = rules._layer_connect_cache = {}
            key = (layer1, layer2)
            hit = cache.get(key)
            if hit is None:
                hit = cache[key] = self._layersDirectlyConnectUncached(
                    layer1, layer2)
            return hit
        return self._layersDirectlyConnectUncached(layer1, layer2)

    def _layersDirectlyConnectUncached(self, layer1, layer2):
        l1 = self._normalizeLayerName(layer1)
        l2 = self._normalizeLayerName(layer2)
        if l1 == l2:
            return True
        rules = Rules.getInstance()
        if rules is None:
            return False
        layer_obj_1 = rules.getLayer(l1)
        layer_obj_2 = rules.getLayer(l2)
        if layer_obj_1 is None or layer_obj_2 is None:
            return False
        mat1 = getattr(layer_obj_1, "material", None)
        mat2 = getattr(layer_obj_2, "material", None)
        try:
            from .layer import Material
            cut_mat = Material.CUT
        except Exception:
            cut_mat = None
        # Cut aliases sharing GDS number+datatype are the same physical via
        # (e.g. ``CO`` / ``NDIFFC`` / ``PDIFFC`` / ``PCO`` all GDS 33). Only
        # apply this to cuts — diffusion aliases (``OD`` / ``PDIFF`` /
        # ``NDIFF`` / ``PTAP`` / ``NTAP``) also share GDS 22 but are isolated
        # by transistor gates, so unifying them cascades nets into shorts.
        if cut_mat is not None and mat1 == cut_mat and mat2 == cut_mat:
            n1 = getattr(layer_obj_1, "number", None)
            n2 = getattr(layer_obj_2, "number", None)
            d1 = getattr(layer_obj_1, "datatype", None)
            d2 = getattr(layer_obj_2, "datatype", None)
            if n1 is not None and n1 == n2 and d1 == d2:
                return True
        # Stack-adjacency by name (each layer points at its immediate next /
        # previous cut or metal). Bidirectional check.
        if getattr(layer_obj_1, "next", "") == l2:
            return True
        if getattr(layer_obj_1, "previous", "") == l2:
            return True
        if getattr(layer_obj_2, "next", "") == l1:
            return True
        if getattr(layer_obj_2, "previous", "") == l1:
            return True
        # Stack-adjacency by GDS *for cut endpoints only*: a layer's
        # ``next`` / ``previous`` can name any cut alias; if the target cut
        # shares its GDS pair with the other layer, treat as connected.
        # This covers cases like ``PO`` whose ``next=CO`` should connect to
        # ``NDIFFC``-named contacts that share GDS 33 with ``CO``.
        def _gds(obj):
            return (getattr(obj, "number", None), getattr(obj, "datatype", None))
        gds1, gds2 = _gds(layer_obj_1), _gds(layer_obj_2)
        for direction in ("next", "previous"):
            tgt_name = getattr(layer_obj_1, direction, "")
            tgt = rules.getLayer(tgt_name) if tgt_name else None
            if (tgt is not None
                    and getattr(tgt, "material", None) == cut_mat
                    and _gds(tgt) == gds2 and mat2 == cut_mat):
                return True
            tgt_name = getattr(layer_obj_2, direction, "")
            tgt = rules.getLayer(tgt_name) if tgt_name else None
            if (tgt is not None
                    and getattr(tgt, "material", None) == cut_mat
                    and _gds(tgt) == gds1 and mat1 == cut_mat):
                return True
        return False

    def _isConnectivityPropagationLayer(self, layer_name):
        """Connectivity checks only propagate through explicit conductors."""
        rules = Rules.getInstance()
        if rules is None:
            return False
        layer_obj = rules.getLayer(self._normalizeLayerName(layer_name))
        if layer_obj is None:
            return False
        try:
            from .layer import Material
            allowed = {Material.METAL, Material.POLY, Material.CUT}
        except Exception:
            return False
        return getattr(layer_obj, "material", None) in allowed

    def _layersConnectForConnectivity(self, layer1, layer2):
        if not self._isConnectivityPropagationLayer(layer1):
            return False
        if not self._isConnectivityPropagationLayer(layer2):
            return False
        return self._layersDirectlyConnect(layer1, layer2)

    def _connectedComponentsFromRects(self, rects):
        components = []
        seen = [False] * len(rects)
        for i, rect in enumerate(rects):
            if seen[i]:
                continue
            queue = [i]
            seen[i] = True
            comp = []
            while queue:
                idx = queue.pop()
                current = rects[idx]
                comp.append(current)
                for j, other in enumerate(rects):
                    if seen[j]:
                        continue
                    if not self._layersDirectlyConnect(current.layer, other.layer):
                        continue
                    if not self._rectsTouchOrOverlap(current, other):
                        continue
                    seen[j] = True
                    queue.append(j)
            components.append(comp)
        return components

    def collapseRepresentativeRects(self, net, rects):
        if not rects:
            return []
        same_net_rects = [rr for rr in self._collectPhysicalRects() if getattr(rr, "net", "") == net]
        if not same_net_rects:
            return list(rects)
        components = self._connectedComponentsFromRects(same_net_rects)
        grouped = {}
        floating_index = 0
        for rect in rects:
            key = None
            for idx, comp in enumerate(components):
                if any(self._layersDirectlyConnect(rect.layer, rr.layer) and self._rectsTouchOrOverlap(rect, rr) for rr in comp):
                    key = ("component", idx)
                    break
            if key is None:
                key = ("floating", floating_index)
                floating_index += 1
            grouped.setdefault(key, []).append(rect)
        out = []
        for comp_rects in grouped.values():
            out.append(sorted(comp_rects, key=lambda r: (r.x2, r.centerY(), r.y1), reverse=True)[0])
        out.sort(key=lambda r: (r.centerY(), r.centerX(), r.x1))
        return out

    @staticmethod
    def _applyTransformChain(rect, xforms):
        """Place a rect through a chain of instances, innermost first.

        `xforms` is the instance chain from the cell being asked down to
        the cell the rect was drawn in, OUTERMOST FIRST. Each instance
        maps its own cell's frame into its parent's, so composing them
        from the inside out is the whole of the placement -- translation,
        mirror and rotation together, applied ONCE.

        This replaces `_applyInstanceAngle`, which translated on the way
        down and folded the flat list on the way back up. The fold was
        correct only relative to where the walk began, which is why
        `checkroutes` gave one answer for a mirrored block asked directly
        and another for the same block asked through its parent.
        """
        for inst in reversed(xforms):
            inst._transformRect(rect)
        return rect

    def _collectPhysicalRects(self, obj=None, xforms=(), out=None, active=None,
                              include_ports=False):
        if out is None:
            out = []
        if obj is None:
            obj = self
        if active is None:
            active = set()

        obj_id = id(obj)
        if obj_id in active:
            return out
        active.add(obj_id)

        children = getattr(obj, "children", [])
        for child in children:
            if child is None:
                continue

            if (hasattr(child, "isPort") and child.isPort()) or (hasattr(child, "isInstancePort") and child.isInstancePort()):
                #- Ports are skipped by default: they are not conductors
                #- in their own right and counting them would double the
                #- geometry of every net.
                #-
                #- A router needs them anyway, and needs them marked as
                #- PINS rather than as wire. A pin of another net is not
                #- merely occupied space to be shared -- it is space that
                #- must not be crossed at all. Every routing failure
                #- measured so far has been a trunk run through another
                #- net's pin, and none were visible here because of
                #- this `continue`.
                if include_ports:
                    pr = child.getCopy()
                    self._applyTransformChain(pr, xforms)
                    pr.parent = obj
                    pr.isPin = True
                    #- getCopy() returns a plain Rect and drops the
                    #- port's identity, so the net has to be carried
                    #- across by hand -- without it every pin reads as
                    #- net "?" and none can be told from another.
                    if not pr.net:
                        pr.setNet(getattr(child, "name", "") or "")
                    out.append(pr)
                continue

            if child.isInstance():
                #- `Instance.resolvedCell` does the late lookup, and it
                #- lives there rather than here because the block view
                #- needs the same one and had its own answer -- which
                #- was to skip the instance.
                child_cell = child.resolvedCell() \
                    if hasattr(child, "resolvedCell") \
                    else (getattr(child, "layoutcell", None)
                          or getattr(child, "_cell_obj", None))
                if child_cell is None:
                    cell_name = getattr(child, "cell", "")
                    design = getattr(self, "design", None)
                    if cell_name and design is not None:
                        resolved = design.cells.get(cell_name)
                        if resolved is not None:
                            child.layoutcell = resolved
                            child._cell_obj = resolved
                            child_cell = resolved
                if child_cell is not None:
                    start = len(out)
                    inner = tuple(xforms) + (child,)
                    self._collectPhysicalRects(child_cell, inner, out, active, include_ports)
                    self._resolveChildNets(child, out, start)
                    #- ALWAYS, mirrored or not. The body is now in the
                    #- same frame as the instance's own pins -- both got
                    #- there through `Instance._transformRect`, the pins
                    #- at `setAngle` time and the body just now -- so a
                    #- mirrored instance no longer needs excusing from
                    #- attribution. Skipping it (commit 60f968e) left the
                    #- mirrored bodies netless, and a netless rect is not
                    #- neutral to the connectivity flood: it is a
                    #- conductor belonging to whatever it lies between.
                    self._attributeInstanceBody(child, out, start, xforms)
                    #- AND WHAT THAT CELL PLACES, which its children do
                    #- not say. A cell read from a .mag keeps its own
                    #- paint and drops its `use` records, so a standard
                    #- cell arrived here as its pins and its supply bars
                    #- with nothing of the M2 and M3 inside its via
                    #- stacks -- and every question asked of this list
                    #- (tracks, blockers, the maze router, the
                    #- connectivity check) answered as if those columns
                    #- were free. The cell can traverse its own
                    #- hierarchy; it belongs to no net either way.
                    #- HIDDEN ONLY: the walk above already descended
                    #- into every instance the cell names, and asking
                    #- for the whole subtree would count those twice.
                    #-
                    #- But hidden metal is not all obstacle. It is the
                    #- devices' own drains and the cells' supply via
                    #- stacks, so a hidden rect TOUCHING attributed
                    #- metal of the cell on its layer is that conductor
                    #- and takes its net (flooded, as in
                    #- _attributeInstanceBody). Marking it all as device
                    #- metal blocked a standard cell's output by its own
                    #- drain: REYTR_IVX1_CV's Y lies on MN0's drain li,
                    #- the via onto Y read "pin of !device", and the
                    #- buffer could not be routed at all.
                    flat = getattr(child_cell, "flatMetal", None)
                    if flat is not None:
                        hidden = []
                        for r in flat(hidden_only=True):
                            rr = r.getCopy()
                            self._applyTransformChain(rr, inner)
                            rr.parent = child
                            hidden.append(rr)
                        self._floodHidden(out[start:], hidden)
                        out.extend(hidden)
                continue

            if child.isCell():
                self._collectPhysicalRects(child, xforms, out, active, include_ports)
                continue

            if child.isRect():
                rr = child.getCopy()
                self._applyTransformChain(rr, xforms)
                rr.parent = obj
                if hasattr(child, "route_owner_info"):
                    rr.route_owner_info = child.route_owner_info
                out.append(rr)
                continue

        active.remove(obj_id)
        return out

    def _resolveChildNets(self, inst, out, start):
        """A child's boundary net is the PARENT's net; the rest are the CHILD's.

        A subcell paints its rects with its own net names and the
        parent wires those to nets of its own, so the same conductor
        arrives here twice named -- and the connectivity flood puts
        both names in one component and calls it a SHORT. Measured,
        five at once on LELOTEMP_CCMPR and three on LELOTEMP_BIAS_IBP,
        every one false:

            IBP_1U<0>|VIP  CMPO|VO  VC|VIN
            PWRUP_1V8|PWRUP_B_1V8   IBP_1U|IBP_1U<1>

        netgen matched the same layouts uniquely, which is what said
        they were not geometry. They had been written off as a known
        false positive, and that is worse than the noise: a checker
        that cries short on a correct cell teaches you to skim it.

        The pairing is `InstancePort.childName`, which is what the C++
        original keeps too -- a pointer to the child port, asked for
        its name. It cannot be recovered from geometry: a wrapper
        republishes its ports where it likes, so the instance port's
        rect and the child port's rect are not the same rectangle
        (measured: LELOTEMP_CMPR's VIP sits at y 137000 in its own
        frame and the instance port for it resolves to y 77000).

        AND THE OTHER HALF: a net that is NOT on the boundary is the
        child's own, and its name means nothing outside the child. Left
        bare it collides with whatever the parent happens to call a net
        of its own, and two unrelated conductors come back under one
        label -- which reads as a net that is OPEN, split across two
        components that never touch. Measured on LELOTEMP_BIAS_IBP:
        `VD1` and `VD2` are top-level nets there, and they are ALSO the
        names LELOTEMP_OTAR uses for its own internal drain nodes, four
        levels down and wired to nothing of the sort (BIAS_IBP's VD1
        arrives at OTAR as VIN). netgen matched the same layout
        uniquely. Qualifying the child's internal nets by instance name
        is what makes the label mean one conductor again.

        Only when the pairing is COMPLETE. Without it the boundary set
        is a guess, and qualifying a net that is really on the boundary
        would split a net that is whole -- trading a false open for a
        false open. Alias-only is the safe degradation.
        """
        pairs = inst.portPairs() if hasattr(inst, "portPairs") else []
        alias = {}
        boundary = set()
        for parent_net, child_net in pairs:
            if not child_net:
                continue
            boundary.add(child_net)
            if parent_net and child_net != parent_net:
                alias[child_net] = parent_net
        complete = bool(pairs) and all(cn for _, cn in pairs)
        if not alias and not complete:
            return
        iname = (getattr(inst, "instanceName", "")
                 or getattr(inst, "cell", "") or "")
        for rr in out[start:]:
            n = getattr(rr, "net", "")
            if not n:
                continue
            if n in alias:
                rr.setNet(alias[n])
            elif complete and iname and n not in boundary:
                rr.setNet(f"{iname}/{n}")

    @staticmethod
    def _floodHidden(visible, hidden):
        """Give hidden rects the net of attributed metal they touch on
        their layer, to a fixpoint; the rest is device metal."""
        known = {}
        for rr in visible:
            n = getattr(rr, "net", "")
            if n and not getattr(rr, "device_metal", False):
                known.setdefault(rr.layer, []).append(rr)
        pending = list(hidden)
        changed = True
        while changed and pending:
            changed = False
            rest = []
            for rr in pending:
                hit = None
                for other in known.get(rr.layer, ()):
                    if (rr.x1 <= other.x2 and rr.x2 >= other.x1
                            and rr.y1 <= other.y2 and rr.y2 >= other.y1):
                        hit = other
                        break
                if hit is None:
                    rest.append(rr)
                    continue
                rr.setNet(hit.net)
                known.setdefault(rr.layer, []).append(rr)
                changed = True
            pending = rest
        for rr in pending:
            rr.device_metal = True

    def _attributeInstanceBody(self, inst, out, start, xforms=()):
        """Resolve the rects inside one instance: a net, or an obstacle.

        An instance KNOWS what its terminals are wired to -- its
        InstancePorts carry the net and the placed pin rect -- and until
        now that knowledge never reached the geometry: every rect inside
        a device body came out with no net, was reported as "?", and had
        to be TOLERATED on the pin layer so that a via could land on a
        pin at all. That tolerance is the hole every remaining boundary
        routing failure fell through -- a via pad on a device's own
        rail, relabelled by the connectivity flood, reported as two
        signal nets shorting.

        The rule is the obvious one:

          - a body rect overlapping one of the instance's own pins, on
            the pin's layer, belongs to that pin's NET
          - everything else inside the instance belongs to NO net and is
            a HARD OBSTACLE -- marked ``device_metal``, blocked by the
            track map for every net, never tolerated

        The net FLOODS through the body: a rect touching an attributed
        rect of the same layer takes its net, to a fixpoint. Without
        this, only the rect directly under a pin was attributed, and the
        pin's own conductor one row up -- present in every device --
        blocked the pin's own via: measured, every boundary net in every
        subcell came back "no path, closest approach 0 away", the search
        unable to take its first step off its own pin. Same-layer
        adjacency only: a chain that crosses layers inside a device is
        rare, and a missed one leaves an obstacle, never a wrong net.

        What stays unattributed after the flood is a HARD OBSTACLE. It
        belongs to no terminal reachable from outside, so no via may
        land on it and no run may cross it, for any net.
        """
        #- an instance that IS part of a net -- a via cut placed by a
        #- route -- attributes its whole body to that net: it has no
        #- ports for the flood to seed from, and marking a route's own
        #- via enclosures as obstacles blocks the route from itself
        owner = getattr(inst, "net", "") or ""
        if not owner:
            p = getattr(inst, "parent", None)
            seen_p = set()
            while p is not None and id(p) not in seen_p:
                seen_p.add(id(p))
                if hasattr(p, "isRoute") and p.isRoute():
                    owner = getattr(p, "net", "") or ""
                    break
                p = getattr(p, "parent", None)
        if owner:
            for rr in out[start:]:
                if not getattr(rr, "net", "") and not getattr(rr, "isPin", False):
                    rr.setNet(owner)
            return

        pins = []
        for pi in getattr(inst, "children", []) or []:
            if pi is None:
                continue
            if not ((hasattr(pi, "isPort") and pi.isPort())
                    or (hasattr(pi, "isInstancePort") and pi.isInstancePort())):
                continue
            net = getattr(pi, "name", "") or ""
            if not net:
                continue
            layer = getattr(pi, "routeLayer", "") or getattr(pi, "layer", "")
            #- AN INSTANCE'S PORT RECTS ARE ALREADY TRANSFORMED, and must
            #- never be transformed a second time. `setAngle` mirrored
            #- them when the instance was placed (as `InstancePort` does
            #- in the C++ original), so they sit in the instance's PARENT
            #- frame already. Getting them into the frame this list is
            #- collected in therefore means the OUTER chain only -- the
            #- instances above this one, not this one.
            pr = pi.getCopy()
            self._applyTransformChain(pr, xforms)
            pins.append((net, layer, pr.x1, pr.y1, pr.x2, pr.y2))
        body = [rr for rr in out[start:]
                if not getattr(rr, "net", "") and not getattr(rr, "isPin", False)]
        #- seed: the rect directly under a pin carries the pin's net
        for rr in body:
            layer = getattr(rr, "layer", "")
            for pnet, pl, px1, py1, px2, py2 in pins:
                if pl != layer:
                    continue
                if (rr.x1 < px2 and rr.x2 > px1
                        and rr.y1 < py2 and rr.y2 > py1):
                    rr.setNet(pnet)
                    break
        #- flood: touching metal of the same layer is the same conductor.
        #- Touch includes abutment (closed intervals) -- cicpy draws a
        #- conductor as abutting rects more often than overlapping ones.
        #-
        #- Only the ATTRIBUTED rects of the rect's own layer can extend
        #- the flood, so those are what it scans. It used to rescan the
        #- whole body for every unattributed rect on every pass, which
        #- is the same answer for O(n^3) work: 2.0 BILLION getattr calls
        #- and 109 of 213 profiled seconds on LELOTEMP_CMP, a cell with
        #- four stacks. The index is kept in BODY ORDER, and a rect
        #- joins it the moment it is attributed, so the neighbour that
        #- wins a tie is the same one as before, pass for pass.
        seed_order = {id(rr): i for i, rr in enumerate(body)}
        attributed = {}
        for i, rr in enumerate(body):
            if getattr(rr, "net", ""):
                attributed.setdefault(rr.layer, []).append((i, rr))
        pending = [rr for rr in body if not getattr(rr, "net", "")]
        changed = True
        while changed and pending:
            changed = False
            rest = []
            for rr in pending:
                hit = None
                for _, other in attributed.get(rr.layer, ()):
                    if (rr.x1 <= other.x2 and rr.x2 >= other.x1
                            and rr.y1 <= other.y2 and rr.y2 >= other.y1):
                        hit = other
                        break
                if hit is None:
                    rest.append(rr)
                    continue
                rr.setNet(hit.net)
                changed = True
                same = attributed.setdefault(rr.layer, [])
                same.append((seed_order[id(rr)], rr))
                same.sort(key=lambda t: t[0])
            pending = rest
        for rr in body:
            if not getattr(rr, "net", ""):
                rr.device_metal = True

    def _captureRouteDebug(self, api_name, params):
        callsite = ""
        command = f"{api_name}(" + ", ".join(f"{k}={params[k]!r}" for k in params) + ")"
        #- sys._getframe, not inspect.stack(): inspect builds a
        #- FrameInfo per frame and resolves each frame's module by
        #- scanning sys.modules -- measured at half a second of a
        #- one-second SAR compile, all spent labelling routes that
        #- never error. Walking raw frames records the same callsite.
        try:
            f = sys._getframe(2)
            while f is not None:
                filename = f.f_code.co_filename or ""
                if not (filename.endswith("layoutcell.py")
                        or filename.endswith("cellgroup.py")
                        or filename.endswith("route.py")):
                    callsite = f"{filename}:{f.f_lineno}"
                    break
                f = f.f_back
        except Exception:
            callsite = ""
        return {
            "api": api_name,
            "callsite": callsite,
            "command": command,
        }

    def _annotateRoute(self, route, api_name, params):
        if route is None:
            return None
        debug = self._captureRouteDebug(api_name, params)
        route.debug_api = debug["api"]
        route.debug_callsite = debug["callsite"]
        route.debug_command = debug["command"]
        route.debug_internal = bool(params.get("internal", False))
        return route

    # ---- Connectivity ----
    #
    # The check itself lives in `core/connectivity.py`. What stays here
    # is the geometry it reads (`_collectPhysicalRects`) and the layer
    # rules it asks (`_layersConnectForConnectivity` and friends), both
    # of which the track map and the router read too. These four are the
    # surface everything else in the tree calls, so they keep their
    # names: `cell.checkConnectivity()` means what it always did.

    def connectivity(self):
        from .connectivity import Connectivity
        return Connectivity(self)

    def checkConnectivity(self, target_layer=""):
        return self.connectivity().check(target_layer)

    def checkRouteShorts(self, target_layer=""):
        return self.connectivity().routeShorts(target_layer)

    def reportShorts(self, target_layer=""):
        return self.connectivity().reportShorts(target_layer)

    def reportOpens(self, target_layer=""):
        return self.connectivity().reportOpens(target_layer)

    @staticmethod
    def describeBridge(bridge):
        from .connectivity import Connectivity
        return Connectivity.describeBridge(bridge)

    @staticmethod
    def describeChain(chain):
        from .connectivity import Connectivity
        return Connectivity.describeChain(chain)

    # ---- Translated utility methods from C++ ----

    def setYoffsetHalf(self, val):
        try:
            self.useHalfHeight = bool(int(val))
        except Exception as e:
            self.log.debug(f"setYoffsetHalf: Could not parse '{val}' as int, using as bool: {e}")
            self.useHalfHeight = bool(val)

    def alternateGroupFlag(self, *_):
        self.alternateGroup = True

    def noPowerRouteFlag(self, *_):
        self.noPowerRoute = True

    def getNodeGraphs(self, regex:str):
        graphs = list()
        for node in self.nodeGraphList:
            if re.search(regex, node):
                graphs.append(self.nodeGraph[node])
        return graphs

    def placeHorizontal(self, val):
        try:
            self._placeHorizontal = int(val) > 0
        except Exception as e:
            self.log.debug(f"placeHorizontal: Could not parse '{val}' as int, using as bool: {e}")
            self._placeHorizontal = bool(val)

    def resetOrigin(self, val):
        try:
            reset = int(val) > 0
        except Exception as e:
            self.log.debug(f"resetOrigin: Could not parse '{val}' as int, using as bool: {e}")
            reset = bool(val)
        if reset:
            self.updateBoundingRect()
            self.translate(-self.x1, -self.y1)

    def parseSubckt(self, obj):
        #- Qt's fromJson reads a missing key as an empty value, and
        #- hand-written parseSubckt blocks lean on that (none of them
        #- carry "class"). cicspi indexes the dict strictly, so fill
        #- the blanks before handing it over.
        def _norm(o, extra=()):
            o = dict(o)
            o.setdefault("class", "")
            o.setdefault("name", "")
            o.setdefault("nodes", [])
            o.setdefault("properties", {})
            for k in extra:
                o.setdefault(k, "")
            return o
        obj = _norm(obj)
        obj["devices"] = [_norm(d, ("deviceName",)) for d in obj.get("devices") or []]
        obj["instances"] = [_norm(i, ("deviceName", "subcktName", "groupName"))
                            for i in obj.get("instances") or []]
        ckt = spi.Subckt()
        ckt.fromJson(obj)
        self.ckt = ckt

    def setSpiceParam(self, arr):
        if arr is None or len(arr) < 3 or self.ckt is None:
            return
        cktinst = arr[0]
        param = arr[1]
        value = arr[2]
        from .subcktcompat import instance_of
        inst = instance_of(self.ckt, cktinst)
        if inst is not None:
            inst.setProperty(param, value)

    def getDummyInst(self,subcktName,repl):
        name = None
        if(re.search(r"CH_\d+C\d+F\d+",self.name)):
            name =  re.sub(r"C\d+F\d+",repl,subcktName)

        if(name is not None):
            si = spi.SubcktInstance()
            si.subcktName = name
            si.name = "xdmy__"  + str(self.dummyCounter)
            self.dummyCounter += 1
            return si

        return None

    def getDummyBottomInst(self,subcktName):
        return self.getDummyInst(subcktName,"CTAPBOT")

    def getDummyTopInst(self,subcktName):
        return self.getDummyInst(subcktName,"CTAPTOP")

    def _diffusionRows(self):
        """Every source and drain below this cell as (rect, net), in
        this cell's frame. A net inside a subcell gets a name of its own."""
        layer = self._pinLayer()
        out = []
        for inst in self.children:
            if not inst.isInstance() or inst.isCut():
                continue
            out += self._rowsOf(inst, layer)
        return out

    @staticmethod
    def _rowsOf(inst, layer):
        ports = [p for p in inst.children if p.isPort()]
        names = {p.childName: p.name for p in ports}
        sub = getattr(inst, "layoutcell", None)
        if sub is None:
            return []
        if any(c.isInstance() and not c.isCut() for c in sub.children):
            out = []
            for r, net in sub._diffusionRows():
                r = r.getCopy()
                inst._transformRect(r)
                out.append((r, names.get(net, f"{inst.instanceName}/{net}")))
            return out
        return [(p.get(layer), p.name) for p in ports if p.childName in ("S", "D")]

    def edgeRoutes(self, side):
        """The routes that would be in the way of a cell sharing the last
        row on `side`, "low" or "high".

        From the outermost gate to the dummy poly the two cells lie on
        top of each other. There a cell may have the net of its last row
        only: the nmos net left of the middle, the pmos net right of it,
        or one net all the way across. Nothing may go past that row.
        """
        from .columns import gap, rule
        layer = self._pinLayer()
        rows = self._diffusionRows()
        gates = [p.get("PO") for c in self._devices() for p in c]
        gates = [g for g in gates if g is not None]
        if not rows or not gates:
            return []
        sign = 1 if side == "high" else -1
        out = lambda r: r.y2 if sign > 0 else -r.y1       # how far out
        inn = lambda r: r.y1 if sign > 0 else -r.y2
        last = max(out(r) for r, _ in rows)
        edge = [r for r, _ in rows if out(r) == last]
        gate = max(out(g) for g in gates)
        #- a gate contact sticks out from its gate by this much
        pad = rule("CO", "minwidth", "width") + 2 * rule("PO", "COenclosure")
        zone = gate + pad - min(g.height() for g in gates)
        mid = self.trackX(0)
        metal = [m for m in self.flatMetal() if not m.layer.startswith("PO")]
        ring = lambda m: m.x2 < min(r.x1 for r, _ in rows) or m.x1 > max(r.x2 for r, _ in rows)
        metal = [m for m in metal if out(m) > zone and not ring(m)]
        left = [r for r in edge if r.centerX() < mid]
        right = [r for r in edge if r.centerX() > mid]

        def connected(seed):
            got, grow, left_ = [], list(seed), list(metal)
            while grow:
                r = grow.pop()
                mine = [m for m in left_ if gap(m, r) <= 0]
                left_ = [m for m in left_ if gap(m, r) > 0]
                got += mine
                grow += mine
            return got
        l, r = connected(left), connected(right)
        both = {id(m) for m in l} & {id(m) for m in r}
        #- one net across: the row's own wire joins the two sides
        across = any(id(m) in both and m.x1 <= min(q.x1 for q in left)
                     and m.x2 >= max(q.x2 for q in right) for m in l)
        half = rule(layer, "minspace", "space") // 2
        ok = set()
        if across:
            ok = both
        else:
            ok = ({id(m) for m in l if m.x2 <= mid - half}
                  | {id(m) for m in r if m.x1 >= mid + half})
        return [m for m in metal if out(m) > last or id(m) not in ok]

    def _devices(self):
        """The ports of every transistor below this cell, in this frame."""
        for inst in self.children:
            if not inst.isInstance() or inst.isCut():
                continue
            sub = getattr(inst, "layoutcell", None)
            if sub is None:
                continue
            if any(c.isInstance() and not c.isCut() for c in sub.children):
                for ports in sub._devices():
                    moved = []
                    for p in ports:
                        q = p.get("PO")
                        if q is not None:
                            inst._transformRect(q)
                            moved.append(_PortRect(q))
                    yield moved
            else:
                yield [p for p in inst.children if p.isPort() and p.childName == "G"]

    def _tooClose(self, a, b):
        """True when metal of instance `a` is nearer to metal of `b` than
        the smallest spacing without touching it."""
        from .columns import gap, rule

        def metal(inst):
            out = []
            for r in inst.layoutcell.flatMetal():
                if not r.layer.startswith("PO"):
                    r = r.getCopy()
                    inst._transformRect(r)
                    out.append(r)
            return out
        above = [r for r in metal(a) if r.y2 > b.y1 - rule(r.layer, "space")]
        for q in metal(b):
            if q.y1 > a.y2 + rule(q.layer, "space"):
                continue
            near = [r for r in above if r.layer == q.layer
                    and gap(r, q) < rule(q.layer, "minspace", "space")]
            #- close, and joined by nothing that touches both
            if near and all(gap(r, q) > 0 for r in near):
                return True
            for r in near:
                if gap(r, q) > 0 and not any(gap(m, q) <= 0 and gap(m, r) <= 0
                                             for m in near if m is not r):
                    return True
        return False

    def getPlaceOrder(self):
        "The instances in the order place() takes them, group by group."
        return self.ckt.orderInstancesByGroup()

    def _shareRow(self, below, inst):
        """Move `inst` down so that its lowest diffusion lies on the
        highest of the cell below, if they are the same nets all the way
        across. The dummy poly of each cell then lies on a gate of the
        other, as it does between two transistors of one cell."""
        layer = self._pinLayer()

        def edge(i, pick):
            rows = self._rowsOf(i, layer)
            if not rows:
                return None, None
            y = pick(r.y1 for r, _ in rows)
            return y, {(r.x1, r.x2, net) for r, net in rows if r.y1 == y}
        ya, a = edge(below, max)
        yb, b = edge(inst, min)
        if a and a == b:
            for i, side in ((below, "high"), (inst, "low")):
                if getattr(i, "angle", "") == "MX":
                    side = "low" if side == "high" else "high"
                bad = i.layoutcell.edgeRoutes(side)
                if bad:
                    self.log.warning(f"_shareRow: {i.instanceName} ({i.layoutcell.name}) has "
                                     f"routes at its {side} edge and shares no row there: "
                                     + ", ".join(sorted({m.layer for m in bad})))
                    return
            y0 = inst.y1
            inst.moveTo(inst.x1, inst.y1 - (yb - ya))
            if self._tooClose(below, inst):
                inst.moveTo(inst.x1, y0)
                self.log.info(f"_shareRow: {inst.instanceName} and {below.instanceName} "
                              "have wires too close to each other to share a row")
                return
            self.log.info(f"_shareRow: {inst.instanceName} shares a row with {below.instanceName}")

    def place(self):

        um = 10000

        next_gbreak = self.place_groupbreak.pop(0)
        next_xspace = self.place_xspace.pop(0)
        next_yspace = self.place_yspace.pop(0)

        next_x = 0
        next_y = 0

        #- The running placement point. The C++ place() starts it at the
        #- origin; without this the first dummy instance of a group reads
        #- x and y before the loop has assigned them
        x = 0
        y = 0

        prevgroup = ""

        #- A cell with no netlist places nothing. The C++ guards this at
        #- the top of place() (`if(!_subckt) return;`); without it a cell
        #- whose name is absent from the .spi -- a pure geometry cell,
        #- say -- dies on the first read of self.ckt instead.
        if(self.ckt is None):
            return

        ymax = 0
        yorg = 0
        xorg = 0

        groupcount = 0
        first = True
        startGroup = False
        endGroup = False
        prevcell = None
        previnst = None
        mirror_y = False

        #- ciccreator walks the netlist AS WRITTEN -- a group starts
        #- when the instance name's group changes, and the schematic's
        #- order IS the floorplan. cicpy's own flow sorts by group for
        #- stability across netlisters; the goldens pin the raw order.
        from .route import Route
        if Route.compat == "ciccreator":
            _insts = list(self.ckt.instances)
        else:
            _insts = self.getPlaceOrder()
        for inst in _insts:

            name = inst.name
            #- fill devices belong to the LAYOUT generator
            #- (fillDummyTransistors); a schematic carries them only
            #- so LVS can match the physical cell. Placing them from
            #- the netlist would double every fill.
            if name.startswith("xfill_"):
                self.log.info(f"place: skipping schematic fill {name}")
                continue
            group = inst.groupName
            #- alternateGroup mirrors every OTHER group about Y (C++
            #- place: mirror_y flips on each group change)
            if(group != prevgroup and prevgroup != ""):
                mirror_y = not mirror_y
            if(group != prevgroup or prevgroup == ""):
                startGroup = True
                if(previnst is not None):
                    dname = self.getDummyTopInst(inst.subcktName)
                    if(dname is not None):
                        dummy = self.addInstance(dname,x,y)
                        x = dummy.x1
                        y = dummy.y2
                        next_y = y
                if(next_y > ymax):
                    ymax = next_y
                if(next_gbreak == groupcount):
                    y = ymax + next_yspace
                    yorg = y
                    if(len(self.place_groupbreak) > 0):
                        next_gbreak = int(self.place_groupbreak.pop(0))
                    x = 0
                else:
                    y = yorg

                if(first):
                    x = 0
                else:
                    x = next_x + next_xspace
                    if(len(self.place_xspace) > 0):
                        next_xspace = int(self.place_xspace.pop(0))

                groupcount += 1

            if(startGroup):
                dname = self.getDummyBottomInst(inst.subcktName)
                if(dname is not None):
                    dummy = self.addInstance(dname,x,y)
                    x = dummy.x1
                    y = dummy.y2

            # Handle property-based offsets and mirroring similar to C++
            inst_x = x
            inst_y = y
            if inst.hasProperty("xoffset"):
                off = inst.getPropertyString("xoffset")
                if off != "width":
                    try:
                        inst_x = inst_x + Rules.getInstance().get("ROUTE","horizontalgrid")*float(off)
                    except Exception as e:
                        self.log.warning(f"Could not parse xoffset '{off}' for instance {inst.name}: {e}")
                        pass
            if inst.hasProperty("yoffset"):
                offy = inst.getPropertyString("yoffset")
                if offy != "height":
                    try:
                        inst_y = inst_y + Rules.getInstance().get("ROUTE","verticalgrid")*float(offy)
                    except Exception as e:
                        self.log.warning(f"Could not parse yoffset '{offy}' for instance {inst.name}: {e}")
                        pass

            linst = self.addInstance(inst,inst_x,inst_y)

            #- a netlist can pin an instance's orientation (C++ place)
            if inst.hasProperty("angle"):
                a = inst.getPropertyString("angle")
                if a == "180":
                    linst.setAngle("MY")
                elif a == "MX":
                    linst.setAngle("MX")

            if name in self.placeAngles:
                linst.setAngle(self.placeAngles[name])

            if self.alternateGroup and mirror_y:
                linst.setAngle("MY")

            if self.overlapCells and prevcell is not None and not startGroup:
                self._shareRow(prevcell, linst)

            #- the reference tracks the LAST instance's right edge, not
            #- the widest: a group ending in a narrow cell starts the
            #- next column at that narrow edge (C++: next_x=inst->x2())
            if Route.compat == "ciccreator":
                next_x = linst.x2
            elif(linst.x2 > next_x):
                next_x = linst.x2
            next_y = linst.y2

            if(next_y > ymax):
                ymax = next_y

            x = linst.x1
            #- setYoffsetHalf: rows stack at HALF the instance height,
            #- which is how a standard-cell library shares its supply
            #- rails between rows (C++: y += (inst->y2()-instance_y)/2)
            if self.useHalfHeight:
                y = y + (linst.y2 - inst_y) // 2
            else:
                y = next_y

            prevcell = linst
            previnst = inst

            prevgroup = group
            first = False
            startGroup = False


        if(previnst is not None):
             dname = self.getDummyTopInst(inst.subcktName)
             if(dname is not None):
                 dummy = self.addInstance(dname,x,y)
                 x = dummy.x1
                 y = dummy.y2
                 next_y = y
        #- C++ place() closes with updateBoundingRect -- for a cell
        #- with devices but no instances this is the recompute that
        #- picks up a boundaryIgnoreRouting the object file just set
        self.updateBoundingRect()

    def addPortRectangle(self, layer, x1, y1, width, height, angle, portname):
        self.log.info(f"addPortRectangle(layer={layer}, x1={x1}, y1={y1}, width={width}, height={height}, angle={angle}, portname={portname})")
        r = Rect(layer,x1,y1,width,height)
        if angle == "R90":
            r.rotate(90)
        elif angle == "R180":
            r.rotate(90); r.rotate(90)
        elif angle == "R270":
            r.rotate(90); r.rotate(90); r.rotate(90)
        p = Port(portname)
        p.set(r)
        self.add(r)
        self.add(p)

    def addPortFromRect(self, node, rect, routeLayer=None, pinLayer=None):
        self.log.info(
            f"addPortFromRect(node={node}, routeLayer={routeLayer}, pinLayer={pinLayer}, rect={None if rect is None else rect.layer})"
        )
        if rect is None:
            self.log.error(f"addPortFromRect: no rectangle for node {node}")
            return None
        rr = rect.getCopy(routeLayer) if routeLayer else rect.getCopy()
        port = self.updatePort(node, rr, routeLayer=routeLayer, pinLayer=pinLayer)
        return port

    def addRouteFromRects(self, net, layer, startRects, stopRects, routeType, options=""):
        self.log.info(
            f"addRouteFromRects(net={net}, layer={layer}, routeType={routeType}, options={options}, start={len(startRects or [])}, stop={len(stopRects or [])})"
        )
        if not startRects or not stopRects:
            self.log.error(f"addRouteFromRects: missing rectangles for net {net}")
            return None
        from .route import Route
        route = Route(net, layer, startRects, stopRects, options, routeType)
        self._annotateRoute(route, "addRouteFromRects", {
            "net": net,
            "layer": layer,
            "routeType": routeType,
            "options": options,
            "start_count": len(startRects or []),
            "stop_count": len(stopRects or []),
        })
        self.add(route)
        route.route()
        return route

    def collectPhysicalRects(self, net="", layer="", root=None):
        rects = self._collectPhysicalRects(root) if root is not None else self._collectPhysicalRects()
        out = []
        for rect in rects:
            if layer and rect.layer != layer:
                continue
            if net and getattr(rect, "net", "") != net:
                continue
            out.append(rect)
        return out

    def addRouteRingOnRect(self, layer:str, name:str, rect:Rect, location:str="rtbl", widthmult:int=1, spacemult:int=2, useGridForSpace:bool=True, exportPort:bool=False, straps=None, strap_gaps=None):
        self.log.info(
            f"addRouteRingOnRect(layer={layer}, name={name}, location={location}, widthmult={widthmult}, spacemult={spacemult}, useGridForSpace={useGridForSpace}, exportPort={exportPort})"
        )
        if rect is None:
            self.log.error(f"addRouteRingOnRect: no rectangle for {name}")
            return None
        mw = Rules.getInstance().get(layer, "width")*widthmult
        if useGridForSpace:
            xgrid = Rules.getInstance().get("ROUTE","horizontalgrid")*spacemult + mw
            ygrid = Rules.getInstance().get("ROUTE","horizontalgrid")*spacemult + mw
        else:
            xgrid = Rules.getInstance().get(layer, "space")*spacemult + mw
            ygrid = Rules.getInstance().get(layer, "space")*spacemult + mw
        rr = RouteRing(layer, name, rect.getCopy(), location, ygrid, xgrid, mw, straps=straps, strap_gaps=strap_gaps)
        if rr:
            self.named_rects[f"ring_{name}"] = rr
            self.named_rects[f"ring_b_{name}"] = rr.getPointer("bottom")
            self.named_rects[f"ring_t_{name}"] = rr.getPointer("top")
            self.named_rects[f"ring_l_{name}"] = rr.getPointer("left")
            self.named_rects[f"ring_r_{name}"] = rr.getPointer("right")
            self.add(rr)
            if exportPort:
                self.addPortFromRect(name, rr.getDefault())
        return rr

    def addDirectedRoute(self, layer:str, net:str, route:str, options:str=""):
        """Resolve a `startPath{routeType}stopPath` route string and add the
        resulting Route to this layout. Returns the Route on success,
        ``None`` on parse / lookup / construction failure.
        """
        self.log.info(f"addDirectedRoute(layer={layer}, net={net}, route={route}, options={options})")
        # route is of form: startRegex + routeType symbols + stopRegex.
        # A bus index is written xnd1<0>, and < and > are also route type
        # characters, so the endpoints have to be masked before the split
        # or every bussed instance fails to parse.
        masked = re.sub(r"<\d+(?::\d+)?>", lambda mm: "\x00" * len(mm.group(0)), route)
        m = re.match(r"^([^-\|<>]*)([-\|<>]+)([^-\|<>]*)$", masked)
        if not m:
            self.log.error(f"Could not parse route command '{route}'")
            return None
        startRegex = route[m.start(1):m.end(1)]
        routeType = route[m.start(2):m.end(2)]
        stopRegex = route[m.start(3):m.end(3)]
        start = self.findAllRectangles(startRegex, layer)
        stop = self.findAllRectangles(stopRegex, layer)
        if len(start) > 0 and len(stop) > 0:
            try:
                from .route import Route
                r = Route(net, layer, start, stop, options, routeType)
                self._annotateRoute(r, "addDirectedRoute", {
                    "layer": layer,
                    "net": net,
                    "route": route,
                    "options": options,
                })
                self.add(r)
                return r
            except Exception as e:
                self.log.error(f"addDirectedRoute: Failed to create route for net '{net}': {e}.")
                return None
        else:
            self.log.error(f"Route did not work [ {layer} {net} {route} {options} ] stop={len(stop)} start={len(start)}")
            return None

    def addVerticalRect(self, layer:str, path:str, cuts:int=0):
        self.log.info(f"addVerticalRect(layer={layer}, path={path}, cuts={cuts})")
        rects = self.findAllRectangles(path, layer)
        for r in rects:
            width = r.width()
            if cuts and int(cuts) > 0:
                #- with a cut count, the strap is as wide as THAT CUT,
                #- not as wide as the pin it rises from (the C++ takes
                #- inst->width() of the M1-to-layer cut)
                from .cut import Cut
                inst = Cut.getInstance("M1", layer, int(cuts), 1)
                if inst is not None:
                    width = inst.width()
            rn = Rect(layer, r.x1, self.y1, width, self.height())
            self.add(rn)

    def addHorizontalRect(self, layer:str, path:str, xsize:float=1, ysize:float=1):
        self.log.info(f"addHorizontalRect(layer={layer}, path={path}, xsize={xsize}, ysize={ysize})")
        xspace = Rules.getInstance().get("ROUTE","horizontalgrid")*xsize
        yspace = Rules.getInstance().get("ROUTE","verticalgrid")*ysize
        rects = self.findAllRectangles(path, layer)
        for r in rects:
            if xspace > 0:
                x = r.x1
                y = r.y1 + yspace
                width = xspace
            else:
                x = r.x1 + xspace
                y = r.y1 + yspace
                width = -xspace
            rn = Rect(layer, x, y, width, r.height())
            self.add(rn)

    def addRouteHorizontalRect(self, layer:str, rectpath:str, x:int, name:str=""):
        self.log.info(f"addRouteHorizontalRect(layer={layer}, rectpath={rectpath}, x={x}, name={name})")
        rects = self.findAllRectangles(rectpath, layer)
        xgrid = Rules.getInstance().get("ROUTE","horizontalgrid")
        mw = Rules.getInstance().get(layer, "width")
        for r in rects:
            p = Rect(layer, r.x1, r.y1, xgrid*x, mw)
            if name != "":
                self.named_rects[name] = p
            self.add(p)

    def addVia(self, startlayer:str, stoplayer:str, path:str, hcuts:int,
               vcuts:int=1, offset:float=0, name:str="", yoffset:float=0):
        """Drop a via on each rect `path` finds on `startlayer`.

        `offset`/`yoffset` are in ROUTE grid pitches. `name` publishes
        the via's top metal as a named rect for later commands to
        route to (C++ LayoutCell::addVia).
        """
        from .cut import Cut
        rules = Rules.getInstance()
        hg = rules.get("ROUTE", "horizontalgrid")
        vg = rules.get("ROUTE", "verticalgrid")
        for r in self.findAllRectangles(path, startlayer):
            if r is None:
                continue
            inst = Cut.getInstance(startlayer, stoplayer, int(hcuts), int(vcuts))
            if inst is None:
                continue
            inst.moveTo(int(r.x1 + offset * hg), int(r.y1 + vg * yoffset))
            if name:
                p = inst.getRect(stoplayer)
                if p is not None:
                    self.named_rects[name] = p
                else:
                    self.log.error(f"Unknown rect {name}")
            self.add(inst)

    def addGuard(self, port:str, gridMultiplier:float, layers:list):
        """Ring the cell with a guard and publish `port` on its M1
        (C++ addGuard). The ring stands off the bounding box by
        `gridMultiplier` vertical route grids on every side.
        """
        from .guard import Guard
        from .port import Port
        from .rules import Rules
        rules = Rules.getInstance()
        r = self.getCopy()
        enc = rules.get("ROUTE", "verticalgrid") * gridMultiplier
        r.adjust(-enc, -enc, enc, enc)
        g = Guard(r, layers)
        self.add(g)
        p = self.getPort(port)
        if p is None:
            p = Port(port)
            self.add(p)
        m1 = g.getRect("M1")
        if p is not None and m1 is not None:
            p.set(m1.getCopy())

    def addPortOnRect(self, port:str, layer:str, path:str=""):
        """Publish `port` on the first rect `path` finds on `layer`.

        `path` defaults to the port's own name (C++ addPortOnRect).
        """
        path = path or port
        rects = self.findAllRectangles(path, layer)
        if not rects:
            self.log.error(f"Could not find port {port} on path {path} in layer {layer}")
            return
        r = rects[0]
        if r.layer != layer:
            self.log.error(f"Layer {r.layer} differs from {port} on rect {path} in layer {layer}")
            return
        self.updatePort(port, r)

    def addPortVia(self, startlayer:str, stoplayer:str, port:str, path:str,
                   vcuts:int, hcuts:int, xoffset:float, yoffset:float, name:str=""):
        """Drop a via beside each rect `path` finds and publish `port`
        on the via's TOP metal -- how a buried pin is brought up to
        where a router can land on it (C++ addPortVia).
        """
        from .cut import Cut
        from .port import Port
        for r in self.findAllRectangles(path, startlayer):
            if r is None:
                continue
            inst = Cut.getInstance(startlayer, stoplayer, int(hcuts), int(vcuts))
            if inst is None:
                continue
            inst.moveTo(int(r.x2 + xoffset * inst.width()),
                        int(r.centerY() + yoffset * inst.height()))
            rstop = inst.getRect(stoplayer)
            if name:
                self.named_rects[name] = rstop
            if port in self.ports:
                self.ports[port].set(rstop)
            else:
                p = Port(port)
                p.set(rstop)
                self.add(p)
            self.add(inst)

    def addPowerConnection(self, name:str, includeInstances:str, location:str, excludeInstances:str=""):
        # Check if node exists in nodeGraph
        if name not in self.nodeGraph:
            return
        router_key = None
        if f"power_{name}" in self.named_rects:
            router_key = f"power_{name}"
        elif f"rail_{name}" in self.named_rects:
            router_key = f"rail_{name}"
        else:
            return
        
        graph = self.nodeGraph.get(name)
        rects = []
        if graph is not None:
            rects = self.getNodeAccessRects(name, self._pinLayer(), includeInstances=includeInstances, excludeInstances=excludeInstances)
            if len(rects) == 0:
                rects = graph.getRectangles(excludeInstances, includeInstances, "")
        routering = self.named_rects[router_key]
        rrect = routering.get(location)
        for r in rects:
            # Create cut between layers
            from .cut import Cut
            ct = Cut.getInstance(r.layer, rrect.layer, 2, 2)
            if ct and ct.width() > r.width():
                ct1x2 = Cut.getInstance(r.layer, rrect.layer, 1, 2)
                ct2x1 = Cut.getInstance(r.layer, rrect.layer, 2, 1)
                if ct1x2 and ct1x2.width() <= r.width():
                    ct = ct1x2
                elif ct2x1 and ct2x1.width() <= r.width():
                    ct = ct2x1
                else:
                    ct = ct1x2 if (ct1x2 and (not ct2x1 or ct1x2.width() <= ct2x1.width())) else ct2x1
            
            # Create a copy of the rectangle
            rr = r.getCopy()
            
            # Adjust position based on location
            if location == "top":
                rr.setTop(rrect.y2)
                if ct:
                    ct.moveTo(rr.centerX() - ct.width()//2, rrect.y1)
            elif location == "bottom":
                rr.setBottom(rrect.y1)
                if ct:
                    ct.moveTo(rr.centerX() - ct.width()//2, rrect.y1)
            elif location == "left":
                rr.setLeft(rrect.x1)
                if ct:
                    ct.moveTo(rrect.x1, rr.centerY() - ct.height()//2)
            elif location == "right":
                rr.setRight(rrect.x2)
                if ct:
                    ct.moveTo(rrect.x1, rr.centerY() - ct.height()//2)
            
            # Add rectangle and cut to routering
            routering.add(rr)
            if ct:
                routering.add(ct)

    def addPowerStrap(self, name:str, includeInstances:str, location:str, excludeInstances:str="", widthmult:int=1, includeGroups:str="", align:str="center", terminals=None):
        """Connect a power net to its ring with a narrow strap on the ring's
        own layer, cut down to the pin.

        This is the counterpart to :meth:`addPowerConnection` for libraries
        whose cells put their pins on the lowest layer and leave the metal
        above empty. ``addPowerConnection`` copies the pin rectangle and
        stretches it to the ring on the *pin's* layer, with the via at the
        ring: from the source of an upper device that drags the pin's layer
        down across the drain and gate of everything below it. It is what
        shorted a gate ladder in one design and it shorts a whole row of
        any library shaped that way. Its geometry cannot be changed --
        designs in the wild depend on it -- so the correct behaviour
        lives here instead.

        Three things are different, and all three are needed:

        * the strap is on the ring's layer, not the pin's,
        * the via sits on the pin, not up at the ring,
        * the strap is one routing width, not the full width of the pin. A
          pin can be wider than the device pitch and overlap its neighbours
          in x, so a pin-wide strap blocks the column that a signal needs
          for its own via stack even when it shorts nothing.
        """
        self.log.info(
            f"addPowerStrap(name={name}, includeInstances={includeInstances}, location={location}, excludeInstances={excludeInstances}, widthmult={widthmult})"
        )
        if name not in self.nodeGraph:
            return
        router_key = None
        if f"power_{name}" in self.named_rects:
            router_key = f"power_{name}"
        elif f"rail_{name}" in self.named_rects:
            router_key = f"rail_{name}"
        else:
            self.log.error(f"addPowerStrap: no ring or rail for {name}")
            return

        graph = self.nodeGraph.get(name)
        if graph is None:
            return
        if terminals:
            #- Strap only the named terminals. With a library that rings its
            #- devices, the body pin is the one worth strapping: it sits in
            #- the guard column, so the strap runs up inside the guard and
            #- crosses nothing, and one of them carries the whole guard
            #- network to the ring. The sources are already on the guard,
            #- see addPowerGuardConnection.
            rects = []
            for port in getattr(graph, "ports", []):
                inst = getattr(port, "parent", None)
                if inst is None or not inst.isInstance():
                    continue
                if getattr(port, "childName", "") not in terminals:
                    continue
                if not self._instance_matches_route_scope(inst, includeInstances=includeInstances, excludeInstances=excludeInstances):
                    continue
                rr = port.get(self._pinLayer()) if hasattr(port, "get") else None
                if rr is not None:
                    rects.append(rr)
        else:
            rects = self.getNodeAccessRects(
                name, self._pinLayer(), includeInstances=includeInstances,
                excludeInstances=excludeInstances, includeGroups=includeGroups)
            if len(rects) == 0:
                rects = graph.getRectangles(excludeInstances, includeInstances, "")
        if len(rects) == 0:
            self.log.error(f"addPowerStrap: no access rectangles on {name}")
            return

        routering = self.named_rects[router_key]
        rrect = routering.get(location)
        strapLayer = rrect.layer
        width = Rules.getInstance().get(strapLayer, "width") * widthmult

        from .cut import Cut
        vertical = location in ("top", "bottom")
        for r in rects:
            ct = None
            if r.layer != strapLayer:
                ct = self._fittedCut(r, strapLayer)
                if ct is None:
                    self.log.error(
                        f"addPowerStrap: no cut from {r.layer} to {strapLayer} fits the {name} pin")
                    continue

            #- the strap starts at the pin, so the via under it is covered,
            #- and stays inside the pin's own footprint rather than reaching
            #- over a neighbour. ``align`` decides where inside: a power pin
            #- can be wide enough to sit under a neighbouring signal pin's
            #- via stack, and a centred strap then lands a fraction of a
            #- micron from that stack's pad on the same layer. Pushing the
            #- strap to the far edge of its own pin buys that clearance
            #- without moving anything.
            #-
            #- None of that applies when the strap is on the pin's own
            #- layer. There is no via to clear, and the pin already fills
            #- its footprint on that layer, so necking down buys no room
            #- for anyone and only adds resistance and a notch where the
            #- narrow strap meets the wide pin. Same layer, then, the
            #- strap matches the port
            samelayer = ct is None
            if vertical:
                w = r.width() if samelayer else min(width, r.width())
                if samelayer:
                    x1 = int(r.x1)
                elif align == "left":
                    x1 = int(r.x1)
                elif align == "right":
                    x1 = int(r.x2 - w)
                else:
                    x1 = int(r.centerX() - w//2)
                cy = int(r.centerY())
                #- the cut follows the strap, otherwise an aligned strap
                #- leaves its own via uncovered out in the middle of the pin
                if ct:
                    cx = min(max(int(x1 + w//2 - ct.width()//2), int(r.x1)),
                             int(r.x2 - ct.width()))
                    ct.moveTo(cx, int(cy - ct.height()//2))
                if location == "top":
                    y1, y2 = cy, int(rrect.y2)
                else:
                    y1, y2 = int(rrect.y1), cy
                strap = Rect(strapLayer, x1, y1, int(w), int(y2 - y1))
            else:
                h = r.height() if samelayer else min(width, r.height())
                if samelayer:
                    y1 = int(r.y1)
                elif align == "left":
                    y1 = int(r.y1)
                elif align == "right":
                    y1 = int(r.y2 - h)
                else:
                    y1 = int(r.centerY() - h//2)
                cx = int(r.centerX())
                if ct:
                    cy = min(max(int(y1 + h//2 - ct.height()//2), int(r.y1)),
                             int(r.y2 - ct.height()))
                    ct.moveTo(int(cx - ct.width()//2), cy)
                if location == "right":
                    x1, x2 = cx, int(rrect.x2)
                else:
                    x1, x2 = int(rrect.x1), cx
                strap = Rect(strapLayer, x1, y1, int(x2 - x1), int(h))
            strap.net = name

            routering.add(strap)
            if ct:
                routering.add(ct)

    def addPowerGuardConnection(self, name:str, includeInstances:str="", excludeInstances:str="", terminals=("S",), bulk:str="B", layer:str="", widthmult:int=1, options:str=""):
        """Tie every device source on a power net to that device's own bulk
        guard ring, locally, on the layer the pins already live on.

        For a library that rings each device in its own tap, this is the
        whole power connection and there is nothing to strap. The source
        of a device whose source *is* the supply sits a fraction of a
        micron from the guard column beside it, on the same layer, and the
        guard is already continuous up and down the stack and tied left to
        right by the tap cells. So the connection is a short jog at the
        device's own row instead of a rail running the height of the
        column, and every layer above stays empty for signals.

        Contrast addPowerStrap, which is for cells that expose a pin and
        nothing else: it has to carry the net out to a ring, and whatever
        it crosses on the way is the caller's problem.

        Only devices that have both the power net on ``terminals`` and the
        same net on ``bulk`` are connected: a cascode whose source is an
        internal node is left alone for the signal router.

        ``options`` takes ``offsetlow``/``offsethigh``, which shift the
        jog ONE ROUTING WIDTH. Note that this is not the route
        language's half a wire, and the difference is measured: the jog
        is a rect rather than a route, and half a width left it 0.15 um
        from the shape below where li.3 wants 0.17, trading a short for
        two spacing errors. A full width clears both.

        What it is for: the jog is centred on the SOURCE pin, so a cell
        whose poly contacts reach that row gets its GATE tied to the
        supply by it. Measured on REYATR_NCH_2C1F2 -- L=0.22, so its
        poly bars are 2.2 um where the L=0.94 cells' are 9.4, and the
        contact column reaches the jog. Offset that one device type and
        nothing else in the column moves.
        """
        #- default to the technology's pin layer rather than to "M1"
        layer = layer or self._pinLayer()
        self.log.info(
            f"addPowerGuardConnection(name={name}, includeInstances={includeInstances}, excludeInstances={excludeInstances}, terminals={terminals}, bulk={bulk}, layer={layer})"
        )
        graph = self.nodeGraph.get(name)
        if graph is None:
            return

        sources, bulks, insts = {}, {}, {}
        for port in getattr(graph, "ports", []):
            inst = getattr(port, "parent", None)
            if inst is None or not inst.isInstance():
                continue
            if not self._instance_matches_route_scope(inst, includeInstances=includeInstances, excludeInstances=excludeInstances):
                continue
            child = getattr(port, "childName", "")
            if child in terminals:
                sources.setdefault(id(inst), []).append(port)
                insts[id(inst)] = inst
            elif child == bulk:
                bulks.setdefault(id(inst), []).append(port)

        made = 0
        for key, sports in sources.items():
            bports = bulks.get(key)
            if not bports:
                #- source on the supply but bulk somewhere else, or a cell
                #- with no guard of its own. Not ours to connect.
                continue
            for sp in sports:
                s = sp.get(layer) if hasattr(sp, "get") else None
                if s is None:
                    continue
                #- nearest guard, a device can be ringed on both sides
                best = None
                for bp in bports:
                    b = bp.get(layer) if hasattr(bp, "get") else None
                    if b is None:
                        continue
                    d = abs(b.centerX() - s.centerX())
                    if best is None or d < best[0]:
                        best = (d, b)
                if best is None:
                    continue
                b = best[1]
                #- centre to centre, so the jog starts inside the guard and
                #- ends inside the source rather than merely touching them
                x1, x2 = sorted((int(b.centerX()), int(s.centerX())))
                h = int(s.height()) * widthmult
                y1 = int(s.centerY() - h // 2)
                #- A CELL THAT NEEDS THE OFFSET ASKS FOR IT BY ITS NAME.
                #- The jog lands on the source pin's row, and a short
                #- channel cell's poly contact column reaches that row --
                #- so the jog ties the GATE to the supply. That is a
                #- property of the CELL, not of the design placing it, so
                #- the rule belongs here rather than in every sidecar that
                #- ever instantiates one. `1F2` is the width/finger suffix
                #- these libraries use for the short channel device; an
                #- explicit `options` still wins.
                opts = options
                if not opts and re.search(
                        r"1F2", getattr(insts.get(key), "name", "") or ""):
                    opts = "offsetlow"
                if opts:
                    rules = Rules.getInstance()
                    step = int(rules.get(layer, "width")) if rules else h
                    if re.search(r"offsetlow(,|\s|$)", opts):
                        y1 -= step
                    elif re.search(r"offsethigh(,|\s|$)", opts):
                        y1 += step
                r = Rect(layer, x1, y1, x2 - x1, h)
                r.net = name
                self.add(r)
                made += 1
        if made == 0:
            self.log.warning(f"addPowerGuardConnection: nothing connected on {name}")

    def addGuardTie(self, net:str, includeInstances:str="", options:str=""):
        """Tie every source and drain on `net` to its own guard ring.

        The short name for addPowerGuardConnection, and all that a cell
        needs for its supply: addGuardTie("AVSS").
        """
        return self.addPowerGuardConnection(
            net, includeInstances=includeInstances,
            terminals=("S", "D"), options=options)

    def trackX(self, track):
        """The x of a vertical track, counted from the middle of the cell."""
        rules = Rules.getInstance()
        insts = [c for c in self.children if c.isInstance() and not c.isCut()]
        mid = (min(i.x1 for i in insts) + max(i.x2 for i in insts)) / 2
        return int(mid + float(track) * rules.get("ROUTE", "track"))

    def addGateContact(self, path:str, track:float=0, side:str="low", name:str=""):
        """Two contacts on the gates `path` finds, on a track.

        `side` is where the pad sticks out from the gate, "low" or
        "high"; the other edge is flush. `name` names the metal pad, so
        that a route or a port can ask for it.
        """
        from .columns import gateContact
        x = self.trackX(track)
        pads = []
        for inst in [c for c in self.children if c.isInstance() and not c.isCut()]:
            m = re.match(r"^(.*):(\w+)$", path)
            if not m or not re.search("^(" + m.group(1) + ")$", inst.instanceName or ""):
                continue
            port = next((q for q in inst.children if q.isPort()
                         and q.childName == m.group(2)), None)
            gate = port.get("PO") if port is not None else None
            if gate is None:
                continue
            rects = gateContact(gate, x, side)
            for r in rects:
                r.net = port.name
                self.add(r)
            pads.append(rects[-1])
            self._gate_pads = getattr(self, "_gate_pads", {})
            self._gate_pads.setdefault(port.name, []).append(rects[-1])
        if not pads:
            self.log.error(f"addGateContact: no gate on {path}")
        elif name:
            self.named_rects[name] = pads[0]
        return pads

    def addRowRoute(self, net:str, row:str, start:float, stop:float, name:str=""):
        """A thin horizontal wire in the row of the pin `row`, between two
        tracks, for a net that has to change side. It is centred in the
        row and has the smallest width, so that it passes between gate
        contacts. `name` names it for addTrackRoute."""
        from .columns import rule
        layer = self._pinLayer()
        pin = next((r for r in self.findAllRectangles(row, layer) if r), None)
        if pin is None:
            self.log.error(f"addRowRoute: no pin {row}")
            return None
        w, half = rule(layer, "thinwidth", "width"), rule(layer, "width") // 2
        x1, x2 = sorted((self.trackX(start), self.trackX(stop)))
        r = Rect(layer, x1 - half, int(pin.centerY() - w // 2), x2 - x1 + 2 * half, w)
        r.net = net
        self.add(r)
        if name:
            self.named_rects[name] = r
        return r

    def addTrackRoute(self, regex:str, track:float=0, options:str="",
                      includeInstances:str=""):
        """One straight vertical wire on a track, with a straight
        horizontal wire from each pin on the net to it.

        Between two pins the wire stays on the pin layer where the way
        is clear, and goes one layer up where it has to cross another
        wire. The two cuts of a via sit side by side inside the wire.
        Where there is no room for that they sit on top of each other,
        and the pad grows to the side that is clear; "low" or "high" in
        `options` asks for it. "poly" joins the gates of the net in poly.
        "up" goes one layer up all the way, to leave the pin layer free
        for a pin that has to get out.
        """
        from .columns import viaPad, flatVia, rule, gap
        x = self.trackX(track)
        for net in [n for n in self.nodeGraphList if re.search(regex, n)]:
            if ":" in includeInstances or (includeInstances and any(
                    re.fullmatch(includeInstances, n) for n in self.named_rects)):
                #- pins named one by one, "MN1:D|GN": a terminal of an
                #- instance or a named contact
                pins = [q.get() for i in self.children
                        if i.isInstance() and not i.isCut()
                        for q in i.children if q.isPort() and q.name == net
                        and re.fullmatch(includeInstances, f"{i.instanceName}:{q.childName}")]
                pins += [q for n, q in self.named_rects.items()
                         if re.fullmatch(includeInstances, n)]
            else:
                pins = self.getNodeAccessRects(net, self._pinLayer(),
                                               includeInstances=includeInstances)
            if re.search("poly", options):
                gates = [r for r in pins if r.layer == "PO"]
                if len(gates) > 1:
                    w = rule("PO", "width")
                    lo, hi = min(r.y1 for r in gates), max(r.y2 for r in gates)
                    r = Rect("PO", x - w // 2, lo, w, hi - lo)
                    r.net = net
                    self.add(r)
                continue
            layer = self._pinLayer()
            pins = [r for r in pins if r.layer == layer]
            #- the guard ring runs the height of the cell. It is no pin
            #- for a straight wire: addGuardTie connects it
            ring = [q.get(layer) for i in self.children
                    if i.isInstance() and not i.isCut()
                    for q in i.children if q.isPort() and q.childName == "B"]
            ring = {(q.x1, q.y1, q.x2, q.y2) for q in ring
                    if q is not None and q.isVertical()}
            pins = [r for r in pins if (r.x1, r.y1, r.x2, r.y2) not in ring]
            if not includeInstances:
                pins += getattr(self, "_gate_pads", {}).get(net, [])
            #- pins at one height share one wire
            rows = {}
            for r in pins:
                k = (r.y1, r.y2)
                q = rows.get(k, (r.x1, r.x2))
                rows[k] = (min(r.x1, q[0], x), max(r.x2, q[1], x))
            wires = [Rect(layer, a, y1, b - a, y2 - y1)
                     for (y1, y2), (a, b) in sorted(rows.items())]
            if len(wires) < 2:
                self.log.error(f"addTrackRoute: {len(wires)} pins on {net}")
                continue
            need = rule(layer, "minspace", "space")

            def drawn(cell):
                for m in cell.children:
                    if m.isRect() and getattr(m, "net", "") == net:
                        yield (m.layer, m.x1, m.y1, m.x2, m.y2)
                    elif m.isRoute():
                        yield from drawn(m)
            ours = set(drawn(self))
            #- all other metal: not our own wires, and nothing that is
            #- connected to one of our pins
            metal = [m for m in self.flatMetal() if m.layer == layer
                     and (m.layer, m.x1, m.y1, m.x2, m.y2) not in ours]
            grow = list(pins)
            while grow:
                r = grow.pop()
                mine = [m for m in metal if gap(m, r) <= 0]
                metal = [m for m in metal if gap(m, r) > 0]
                grow += mine
            clear = lambda r: sum(1 for m in metal if gap(r, m) < need)
            shapes = list(wires)
            for w in wires:
                if clear(w):
                    self.log.warning(f"addTrackRoute: {net} at y={w.y1} is blocked on {layer}")
            pw = rule(layer, "width")
            up = []                        # for each gap: one layer up?
            for a, b in zip(wires, wires[1:]):
                v = Rect(layer, x - pw // 2, a.y1, pw, b.y2 - a.y1)
                over = clear(v) > 0 or "up" in options.split(",")
                up.append(over)
                if not over:
                    shapes.append(v)
            tops = {}
            m = re.search(r"(low|high)", options)
            for k, w in enumerate(wires):
                if not ((k > 0 and up[k - 1]) or (k < len(up) and up[k])):
                    continue
                tries = [flatVia(layer, x, w)] if not m else []
                tries += [viaPad(layer, x, w, sd, tall) for tall in (False, True)
                          for sd in ([m.group(1)] if m else ["middle", "low", "high"])]
                best = min(((clear(t[1]), k) for k, t in enumerate(tries)))
                if best[0]:
                    self.log.warning(f"addTrackRoute: no room for the via on {net} "
                                     f"at y={w.y1} track {track}")
                rects, _, tops[k] = tries[best[1]]
                shapes += rects
            for k, over in enumerate(up):
                if over:
                    a, b, l = tops[k], tops[k + 1], tops[k].layer
                    w = rule(l, "width")
                    lo, hi = min(a.y1, b.y1), max(a.y2, b.y2)
                    shapes.append(Rect(l, x - w // 2, lo, w, hi - lo))
            for r in shapes:
                r.net = net
                self.add(r)

    TRACKS = (0, -1, 1, -2, 2)        # of a column, the middle first
    #- a trunk also has the room over the transistors and the rings
    TRUNKS = TRACKS + (-3, 3, -4, 4, -5, 5)
    #- and a via stack may stand between two tracks
    STACKS = TRACKS + (-0.5, 0.5, -1.5, 1.5)

    def _column(self, inst):
        """(middle, direction) of the column `inst` stands in: a
        mirrored cell counts its tracks from the other side."""
        return ((inst.x1 + inst.x2) / 2,
                -1 if getattr(inst, "angle", "") == "MY" else 1)

    def addNetRoute(self, regex:str, options:str="", instances:str=""):
        """Connect a net between cells on their tracks, by itself.

        The first of these that is clear of all other metal is drawn:
        a straight wire on the pin layer, one on the layer above, and
        at last a trunk two layers higher, with a horizontal wire on
        the layer between from the place where each pin has room for
        its vias. Among equals the one with the least wire wins.

        `options`: "top" or "bottom" carries the net to that edge of
        the cell and puts its port there; "track=<n>" fixes the track
        of the trunk, "column=<instance>" its column; "trunk" goes
        straight to the trunk. `instances` limits the pins: "XA1|XB2"
        or "XA1:D|XA1:QN".
        """
        from .columns import viaPad, flatVia, rule, gap
        pin, up1 = self._pinLayer(), None
        stack = self._metalStack()
        i0 = stack.index(pin)
        L1, L2, L3, L4 = stack[i0:i0 + 4]
        pitch = Rules.getInstance().get("ROUTE", "track")
        for net in [n for n in self.nodeGraphList if re.search(regex, n)]:
            pins = []
            for i in self.children:
                if not i.isInstance() or i.isCut():
                    continue
                for q in i.children:
                    if not q.isPort() or q.name != net:
                        continue
                    if instances and not (re.fullmatch(instances, i.instanceName or "")
                                          or re.fullmatch(instances, f"{i.instanceName}:{q.childName}")):
                        continue
                    r = q.get(L1)
                    if r is not None and r.layer == L1 and not r.isVertical():
                        pins.append((r, i))
            edge = re.search(r"\b(top|bottom)\b", options)
            if len(pins) + (1 if edge or re.search(r"\b(left|right)\b", options) else 0) < 2:
                self.log.error(f"addNetRoute: {len(pins)} pins on {net}")
                continue
            metal = {l: [] for l in (L1, L2, L3, L4)}
            #- what this net already has is no obstacle
            ours = {(m.layer, m.x1, m.y1, m.x2, m.y2) for m in self.children
                    if m.isRect() and getattr(m, "net", "") == net}
            for m in self.flatMetal():
                if m.layer in metal and (m.layer, m.x1, m.y1, m.x2, m.y2) not in ours:
                    metal[m.layer].append(m)
            grow = [r for r, _ in pins]
            while grow:
                r = grow.pop()
                mine = [m for m in metal[L1] if gap(m, r) <= 0]
                metal[L1] = [m for m in metal[L1] if gap(m, r) > 0]
                grow += mine

            index = {}
            for l, ms in metal.items():
                for m in ms:
                    for k in range(int(m.y1 // pitch), int(m.y2 // pitch) + 1):
                        index.setdefault((l, k), []).append(m)
            spacing = {l: rule(l, "minspace", "space") for l in metal}

            def clear(r):
                need = spacing[r.layer]
                for k in range(int((r.y1 - need) // pitch), int((r.y2 + need) // pitch) + 1):
                    for m in index.get((r.layer, k), ()):
                        if gap(r, m) < need:
                            return False
                return True

            def vert(l, x, a, b):
                w = rule(l, "width")
                return Rect(l, int(x - w // 2), int(a), w, int(b - a))

            def horiz(l, a, b, y1, h):
                return Rect(l, int(min(a, b)), int(y1), int(abs(b - a)), int(h))

            def via(l, x, wire):
                "the first via on `wire` whose pads are clear"
                for t in ([flatVia(l, x, wire)]
                          + [viaPad(l, x, wire, sd, tall) for tall in (False, True)
                             for sd in ("middle", "low", "high")]):
                    if clear(t[1]) and clear(t[2]):
                        return t
                return None

            def wirelen(rs):
                return sum(max(r.width(), r.height()) for r in rs)

            #- the places where the pins of the nets still to come can
            #- have their via stacks. A wire that takes the last place
            #- of such a pin is as good as a short
            done = self._netroute_done = getattr(self, "_netroute_done", set())
            done.add(net)
            if not hasattr(self, "_netroute_places"):
                self._netroute_places = {}
                for i in self.children:
                    if not i.isInstance() or i.isCut():
                        continue
                    pm, ps = self._column(i)
                    for q in i.children:
                        r = q.get(L1) if q.isPort() and q.childName not in ("AVDD", "AVSS") else None
                        if r is None or r.layer != L1 or r.isVertical():
                            continue
                        found = []
                        for s in self.STACKS:
                            x = int(pm + ps * s * pitch)
                            b = horiz(L1, min(r.x1, x), max(r.x2, x), r.y1, r.height())
                            t = flatVia(L1, x, b)
                            u = flatVia(L2, x, t[2])
                            if all(gap(t[2], m) >= spacing[L2] for m in metal[L2]):
                                found.append((t[2], u[2]))
                        self._netroute_places[(i.instanceName, q.childName)] = (q.name, found)
            places = [v for v in self._netroute_places.values()
                      if v[0] not in done and len(v[1]) > 0]

            def harm(shapes):
                "how much the shapes take from the pins still to come"
                up = [q for q in shapes if q.layer in (L2, L3)]
                total = 0
                for n, spots in places:
                    ok = 0
                    for p2, p3 in spots:
                        if all(gap(q, p2 if q.layer == L2 else p3) >= spacing[q.layer]
                               for q in up) and clear(p2) and clear(p3):
                            ok += 1
                    if ok < len(spots):
                        total += 200 if ok == 0 else (len(spots) - ok) / ok
                return total * pitch / 4

            #- sideways out of the cell, on the horizontal layer
            side = re.search(r"\b(left|right)\b", options)
            if side and pins:
                (r0, i), best = pins[0], None
                pm, ps = self._column(i)
                ex = self.x1 if side.group(1) == "left" else self.x2
                for s in self.TRACKS:
                    x = int(pm + ps * s * pitch)
                    b = horiz(L1, min(r0.x1, x), max(r0.x2, x), r0.y1, r0.height())
                    v1 = via(L1, x, b) if clear(b) else None
                    v2 = via(L2, x, v1[2]) if v1 else None
                    if v2 is None:
                        continue
                    h = rule(L3, "width")
                    w3 = horiz(L3, x, ex, v2[2].centerY() - h // 2, h)
                    if clear(w3) and (best is None or w3.width() < best[-1].width()):
                        best = [b] + v1[0] + v2[0] + [w3]
                if best is None:
                    self.log.error(f"addNetRoute: no way for {net}")
                    continue
                for q in best:
                    q.net = net
                    self.add(q)
                w3 = best[-1]
                h = w3.height()
                self.updatePort(net, Rect(L3, w3.x1 if side.group(1) == "left" else w3.x2 - h, w3.y1, h, h), routeLayer=L3)
                self.log.info(f"addNetRoute: {net} on {L3}, to the {side.group(1)}")
                continue
            best = None
            cols = {self._column(i) for _, i in pins}
            fixed = re.search(r"track=(-?[\d.]+)", options)
            tracks = [float(fixed.group(1))] if fixed else self.TRACKS
            #- in one column: the pin layer, then the one above
            if len(cols) == 1 and not edge and "trunk" not in options:
                (mid, sgn), = cols
                for t in tracks:
                    x = int(mid + sgn * t * pitch)
                    br = [horiz(L1, min(r.x1, x), max(r.x2, x), r.y1, r.height())
                          for r, _ in pins]
                    if not all(clear(b) for b in br):
                        continue
                    v = vert(L1, x, min(r.y1 for r in br), max(r.y2 for r in br))
                    if clear(v):
                        got = br + [v]
                        cost = (0, wirelen(got))
                        if best is None or cost < best[0]:
                            best = (cost, got)
                        continue
                    vs = [via(L1, x, b) for b in br]
                    if None in vs:
                        continue
                    v = vert(L2, x, min(q[2].y1 for q in vs), max(q[2].y2 for q in vs))
                    if clear(v):
                        got = br + [r for q in vs for r in q[0]] + [v]
                        cost = (1, wirelen(got) + harm(got))
                        if best is None or cost < best[0]:
                            best = (cost, got)
            #- the trunk
            if best is None:
                where = re.search(r"column=(\w+)", options)
                homes = [self._column(i) for i in self.children if i.isInstance()
                         and not i.isCut() and (not where or i.instanceName == where.group(1))]
                for mid, sgn in dict.fromkeys(homes):
                    for t in (tracks if fixed else self.TRUNKS):
                        tx = int(mid + sgn * t * pitch)
                        got, ends, extra, lows = [], [], 0, []
                        for r, i in pins:
                            pm, ps = self._column(i)
                            one = None
                            for s in self.STACKS:
                                x = int(pm + ps * s * pitch)
                                b = horiz(L1, min(r.x1, x), max(r.x2, x), r.y1, r.height())
                                if not clear(b):
                                    continue
                                v1 = via(L1, x, b)
                                if v1 is None:
                                    continue
                                v2 = via(L2, x, v1[2])
                                if v2 is None:
                                    continue
                                h = rule(L3, "width")
                                w3 = horiz(L3, x, tx, v2[2].centerY() - h // 2, h) if x != tx else v2[2]
                                if not clear(w3):
                                    continue
                                v3 = via(L3, tx, w3) if x != tx else None
                                if v3 is None:
                                    for tall in (True, False):
                                        q = viaPad(L3, tx, w3, "middle", tall)
                                        if clear(q[1]) and clear(q[2]):
                                            v3 = q
                                            break
                                if v3 is None:
                                    continue
                                #- close to the stack of the pin before: join it
                                #- on the horizontal layer, without a via
                                near = [e for e in lows if gap(v3[1], e[0]) < spacing[L3]
                                        or gap(v3[2], e[1]) < spacing[L4]]
                                if near:
                                    e = near[0]
                                    y1 = min(w3.y1, e[0].y1)
                                    j = Rect(L3, e[0].x1, int(y1), e[0].width(),
                                             int(max(w3.y2, e[0].y2) - y1))
                                    if not clear(j):
                                        continue
                                    v3 = ([j], e[0], e[1])
                                sh = [b] + v1[0] + v2[0] + [w3] + v3[0]
                                c = wirelen([b, w3])
                                if one is not None and c >= one[0]:
                                    continue
                                c += harm(sh)
                                if one is None or c < one[0]:
                                    one = (c, sh, v3[2], v3[1])
                            if one is None:
                                got = None
                                break
                            got += one[1]
                            ends.append(one[2])
                            lows.append((one[3], one[2]))
                            extra += one[0]
                        if got is None:
                            continue
                        a, b = min(q.y1 for q in ends), max(q.y2 for q in ends)
                        if edge and edge.group(1) == "top":
                            b = self.y2
                        elif edge:
                            a = self.y1
                        v = vert(L4, tx, a, b)
                        if not clear(v):
                            continue
                        got = got + [v]
                        cost = (2, wirelen([v]) + extra)
                        if best is None or cost < best[0]:
                            best = (cost, got)
            if best is None:
                self.log.error(f"addNetRoute: no way for {net}")
                continue
            for r in best[1]:
                r.net = net
                self.add(r)
            self.log.info(f"addNetRoute: {net} on {best[1][-1].layer}, "
                          f"{wirelen([r for r in best[1] if r.layer != L1]):.0f}")
            if edge:
                v = best[1][-1]
                w = v.width()
                y = v.y2 - w if edge.group(1) == "top" else v.y1
                self.updatePort(net, Rect(v.layer, v.x1, y, w, w), routeLayer=v.layer)

    def _guardRings(self):
        """The guard rings of the devices in this cell: net -> the metal
        on the pin layer that has the ring's sides, full length."""
        layer = self._pinLayer()
        rings = {}
        def walk(cell, chain, names):
            for i in cell.children:
                if not i.isInstance():
                    #- a stack: its devices are the cell's own
                    if i.isCell():
                        walk(i, chain, names)
                    continue
                if i.isCut() or i.layoutcell is None:
                    continue
                ports = {q.childName: q for q in i.children if q.isPort()}
                net = lambda n: names.get(n, n) if chain else n
                if "B" in ports and "S" in ports:
                    r = ports["B"].get(layer)
                    if r is not None:
                        LayoutCell._applyTransformChain(r, chain)
                        n = net(ports["B"].name)
                        rings.setdefault(n, []).append(r)
                else:
                    walk(i.layoutcell, chain + (i,),
                         {q.childName: net(q.name) for q in ports.values()})
        walk(self, (), {})
        #- the port is one piece of the ring: take the metal it is part of
        at = {(r.x1, r.x2): n for n, rs in rings.items() for r in rs}
        rings = {n: [] for n in rings}
        for m in self.flatMetal():
            if m.layer == layer and (m.x1, m.x2) in at:
                rings[at[(m.x1, m.x2)]].append(m)
        return rings

    def addColumnRails(self, bottom:str, top:str, space:int=2, straps=None, shared=""):
        """The supply of a block of logic columns: a rail on the pin
        layer under the columns and one over them, as wide as the guard
        rings. Each ring runs into the rail of its own net. `straps` names
        the layers to lay over the rails and the rings, where the pin
        layer has a high resistance, and the pins are then on the last of
        them. `shared` is "left" or "right": that ring is a neighbour's too,
        and the neighbour has the straps on it."""
        from .routering import strap_over
        layer = self._pinLayer()
        rules = Rules.getInstance()
        rings = self._guardRings()
        lo = min(r.y1 for rs in rings.values() for r in rs)
        hi = max(r.y2 for rs in rings.values() for r in rs)
        left = min(r.x1 for rs in rings.values() for r in rs)
        right = max(r.x2 for rs in rings.values() for r in rs)
        for net, side in ((bottom, -1), (top, 1)):
            w = max(r.width() for r in rings[net])
            s = space * rules.get(layer, "space")
            y = lo - s - w if side < 0 else hi + s
            rail = Rect(layer, int(left), int(y), int(right - left), int(w))
            rail.net = net
            self.add(rail)
            self.named_rects[f"rail_{'b' if side < 0 else 't'}_{net}"] = rail
            bars = [rail]
            for x1, x2 in {(r.x1, r.x2) for r in rings[net]}:
                a = min(r.y1 for r in rings[net] if r.x1 == x1)
                b = max(r.y2 for r in rings[net] if r.x1 == x1)
                v = Rect(layer, int(x1), int(min(a, y)), int(x2 - x1), int(max(b, y + w) - min(a, y)))
                v.net = net
                self.add(v)
                bars.append(v)
            if straps:
                #- clear of the neighbour's metal on the shared ring
                sp = max(rules.get(l, "space") for l in straps)
                edge = {"left": left, "right": right}.get(shared)
                for bar in bars:
                    x1, x2 = int(bar.x1), int(bar.x2)
                    if edge is not None and x1 == left and shared == "left":
                        x1 += int(w + sp)
                    if edge is not None and x2 == right and shared == "right":
                        x2 -= int(w + sp)
                    if x2 <= x1:
                        continue
                    for r in strap_over(self, Rect(layer, x1, int(bar.y1), x2 - x1, int(bar.height())), straps):
                        r.net = net
                    if bar is rail:
                        rail = Rect(straps[-1], x1, int(bar.y1), x2 - x1, int(bar.height()))
            self.updatePort(net, rail.getCopy(), routeLayer=rail.layer)
            self.updateBoundingRect()

    def addGuardStraps(self, net:str, layers=("M2",)):
        """Metal over the upright sides of the guard rings on `net`, from the
        ring to the net's rail, stitched full length.

        The guard ring carries the sources' current to the rail, and on the
        pin layer alone, locali in sky130, the drop along it is tens of
        millivolts: a mirror's units then have different gate-source
        voltages."""
        from .routering import strap_over
        rail = self.named_rects.get(f"rail_{net}")
        rings = self._guardRings().get(net, [])
        if not rings:
            self.log.error(f"addGuardStraps: no guard ring on {net}")
            return
        for x1, x2 in sorted({(r.x1, r.x2) for r in rings}):
            ys = [y for r in rings if r.x1 == x1 for y in (r.y1, r.y2)]
            if rail is not None:
                r = rail.getDefault()
                ys += [r.y1, r.y2]
            bar = Rect(self._pinLayer(), int(x1), int(min(ys)), int(x2 - x1), int(max(ys) - min(ys)))
            for r in strap_over(self, bar, layers):
                r.net = net

    def _tapRow(self, side:str, ring:int):
        """The horizontal part of the guard rings at one edge of a row of
        columns, "top" or "bottom", as (x1, y1, x2, y2) of its metal. `ring`
        is the width of an upright side."""
        pin = self._pinLayer()
        #- the taps go across a column, so they are the long bars there. From
        #- the edge and inwards, as far as they touch
        bars = [m for m in self.flatMetal()
                if m.layer == pin and m.width() > 4 * ring
                and m.width() > 4 * m.height()]
        bars.sort(key=lambda m: m.y1 if side == "bottom" else -m.y2)
        lo, hi, x1, x2 = bars[0].y1, bars[0].y2, bars[0].x1, bars[0].x2
        for m in bars[1:]:
            if m.y1 > hi or m.y2 < lo:
                break
            lo, hi = min(lo, m.y1), max(hi, m.y2)
            x1, x2 = min(x1, m.x1), max(x2, m.x2)
        return int(x1), int(lo), int(x2), int(hi)

    def addGuardBar(self, net:str, side:str, columns, layer="M3", over="M2", bare=(), width=None):
        """A supply without a rail outside the cells: a bar on `layer` that
        lies on the guard rings at the "top" or the "bottom" of a row, and
        meets metal on the upright sides of the rings of its own net.

        `columns` is [(x, y1, y2)], the middle and the ends of each upright
        side on `net` that shall reach the bar. It gets `over` on top of it,
        stitched full length, and a via up to the bar. All of it has the
        outline of the guard: the bar covers the taps from the first ring to
        the last one, and nothing goes past them.

        `bare` lists the x of the sides where something in a cell below comes
        down under the bar: there is no stitch and no via there, only the
        metal, since contacts of two cells may not half overlap. It should
        come down on the middle of the taps, see _tapRow. `width` is that of
        an upright side, for a cell made of finished cells, where the devices
        are too far down to tell.

        The bar has the port of the net."""
        from .cut import Cut
        from .routering import strap_over
        pin = self._pinLayer()
        rings = [r for rs in self._guardRings().values() for r in rs]
        w = int(width) if width else max(int(r.width()) for r in rings)
        below, above = self._tapRow("bottom", w), self._tapRow("top", w)
        low, high = below[1], above[3]
        _, y1, _, y2 = below if side == "bottom" else above
        #- both bars of a row have the same ends, also over logic, which has
        #- guard rings but no taps
        x1 = min([below[0], above[0]] + [int(r.x1) for r in rings])
        x2 = max([below[2], above[2]] + [int(r.x2) for r in rings])
        bar = Rect(layer, x1, y1, x2 - x1, y2 - y1)
        bar.net = net
        self.add(bar)
        self.updatePort(net, bar.getCopy(), routeLayer=layer)
        rules = Rules.getInstance()
        gap = 2 * int(rules.get(over, "width") + rules.get(over, "space"))
        y = (y1 + y2) // 2
        for x, a, b in columns:
            x = int(x)
            a, b = max(min(int(a), y1), low), min(max(int(b), y2), high)
            ring = Rect(pin, x - w // 2, a, w, b - a)
            for r in (ring, Rect(over, ring.x1, a, w, b - a)):
                r.net = net
                self.add(r)
            at_bare = x in bare
            for r in strap_over(self, ring, [over],
                                [(y - gap, y + gap)] if at_bare else []):
                r.net = net
            if not at_bare:
                via = Cut.getInstance(over, layer, 2, 2)
                via.moveTo(x - via.width() // 2, y - via.height() // 2)
                self.add(via)

    def _fittedCut(self, rect, toLayer):
        """Largest cut between ``rect``'s layer and ``toLayer`` that fits
        inside ``rect``. A via wider than the pin it lands on reaches over
        whatever is next to it, which for a tightly packed transistor cell
        is another terminal."""
        from .cut import Cut
        best = None
        for h, v in ((2, 2), (1, 2), (2, 1), (1, 1)):
            ct = Cut.getInstance(rect.layer, toLayer, h, v)
            if ct is None:
                continue
            if ct.width() <= rect.width() and ct.height() <= rect.height():
                if best is None or (ct.width() * ct.height()) > (best.width() * best.height()):
                    best = ct
        return best

    def addRouteConnection(self, path:str, includeInstances:str, layer:str, location:str, options:str, routeTypeOverride:str="", excludeInstances:str="", includeGroups:str=""):
        self.log.info(f"addRouteConnection(path={path}, includeInstances={includeInstances}, layer={layer}, location={location}, options={options}, routeTypeOverride={routeTypeOverride}, excludeInstances={excludeInstances}, includeGroups={includeGroups})")
        routeType = "-|--"
        if routeTypeOverride == "":
            if location == "top":
                routeType = "||"
                options += ",onTopB,fillvcut"
            elif location == "bottom":
                routeType = "||"
                options += ",onTopT,fillvcut"
            elif location == "right":
                routeType = "-"
                options += ",onTopL,fillhcut"
            elif location == "left":
                routeType = "-"
                options += ",onTopR,fillhcut"
        else:
            routeType = routeTypeOverride
        
        for node in list(self.nodeGraphList):
            if not re.search(path, node):
                continue
            rail_key = f"rail_{node}"
            if rail_key not in self.named_rects:
                continue
            rects = self.getNodeAccessRects(node, layer, includeInstances=includeInstances, excludeInstances=excludeInstances, includeGroups=includeGroups, options=options)
            rr = self.named_rects[rail_key]
            if rr:
                routering = rr.get(location)
                empty = []
                for r in rects:
                    stop = [r, routering]
                    from .route import Route
                    ro = Route(node, layer, empty, stop, options, routeType)
                    self._annotateRoute(ro, "addRouteConnection", {
                        "path": path,
                        "includeInstances": includeInstances,
                        "layer": layer,
                        "location": location,
                        "options": options,
                        "routeTypeOverride": routeTypeOverride,
                        "excludeInstances": excludeInstances,
                        "includeGroups": includeGroups,
                    })
                    self.routes.append(ro)
                    rr.add(ro)

    def addAntennaDiode(self, path:str, cell:str="REYTR_ANTX1_CV", layer:str="M1",
                        includeInstances:str="", excludeInstances:str="",
                        includeGroups:str="", location:str="bottom",
                        space:int=0, options:str="", diodePort:str="A"):
        """Hang an antenna diode off every net matching `path`.

        A long wire on a high metal collects charge during processing and
        discharges through whatever gate it reaches; the check is a ratio
        of antenna area to gate area. A diode on the net gives the charge
        somewhere else to go, which is why the fix is a placement and not
        a reroute -- there is nothing wrong with the wire.

        `path` is a regex over net names, the same grammar the other
        route commands take. For each match the diode is placed beside
        the net's own access rects and its `diodePort` is routed to them.

        The diode is a physical-only instance, like the cut cells, so
        placement does not need it in the netlist. LVS DOES: a diode
        extracts as a device where a cut extracts as connectivity, so
        the schematic has to carry the same cell on the same net or the
        comparison will show a device on one side only. That is a real
        edit to the design, not something this command can do for you.
        """
        from .route import Route

        placed = 0
        for node in list(self.nodeGraphList):
            if not re.search(path, node):
                continue
            rects = self.getNodeAccessRects(
                node, layer, includeInstances=includeInstances,
                excludeInstances=excludeInstances, includeGroups=includeGroups,
                options=options)
            if not rects:
                self.log.warning(
                    f"addAntennaDiode: {node} has no {layer} access rect "
                    f"to land a diode on; skipped")
                continue

            #- one diode per net, on the first access rect: the check is
            #- per gate, and a second diode on the same net adds area
            #- without removing a violation
            r = rects[0]
            probe = self.parent.getLayoutCell(cell) if self.parent else None
            if probe is None:
                self.log.warning(
                    f"addAntennaDiode: no layoutcell {cell}; is the "
                    f"library on the scan path?")
                return placed

            pbox = probe.getRect()
            w = int(pbox.width())
            h = int(pbox.height())
            gap = int(space) if space else h
            x = int(r.x1)
            if location == "bottom":
                y = int(r.y1) - h - gap
            elif location == "top":
                y = int(r.y2) + gap
            elif location == "left":
                x = int(r.x1) - w - gap
                y = int(r.y1)
            else:
                x = int(r.x2) + gap
                y = int(r.y1)

            name = f"xantenna_{node}_{placed}"
            inst = self.addPhysicalInstance(cell, name, x, y)
            if inst is None:
                continue

            port = inst.layoutcell.getPort(diodePort) if inst.layoutcell else None
            if port is None:
                self.log.warning(
                    f"addAntennaDiode: {cell} has no port {diodePort}; "
                    f"placed {name} unrouted")
                placed += 1
                continue

            #- a Port IS a Rect, in the diode's own frame; build the
            #- placed copy rather than mutating the library cell's port
            start = Rect(layer, int(port.x1) + x, int(port.y1) + y,
                         int(port.width()), int(port.height()))
            ro = Route(node, layer, [start], [r], options, "-|--")
            self._annotateRoute(ro, "addAntennaDiode", {
                "path": path, "cell": cell, "layer": layer,
                "location": location, "includeInstances": includeInstances,
            })
            self.routes.append(ro)
            placed += 1

        self.log.info(f"addAntennaDiode(path={path}, cell={cell}): "
                      f"placed {placed}")
        return placed

    def addRectangle(self, layer, x1, y1, width, height, angle=""):
        self.log.info(f"addRectangle(layer={layer}, x1={x1}, y1={y1}, width={width}, height={height}, angle={angle})")
        r = Rect(layer,x1,y1,width,height)
        if angle == "R90":
            r.rotate(90)
        elif angle == "R180":
            r.rotate(90); r.rotate(90)
        elif angle == "R270":
            r.rotate(90); r.rotate(90); r.rotate(90)
        self.add(r)

    def _runStackPycells(self):
        """Let every stack that ships a pycell route itself, before the
        parent routes anything.

        Opt-in by the existence of a `<STACKCELL>.py` beside the design,
        so a cell with no such file is untouched and every existing
        design behaves exactly as before. The built-in stack router is
        NOT run from here: it would add internal routing to every design
        that ever called addStack, which is not this method's business.
        """
        try:
            from .subcell import run_stack_pycells
            from cicpy.sidecar import ClassicSidecar
        except Exception:
            return
        try:
            run_stack_pycells(self, log=self.log)
        except ClassicSidecar:
            raise
        except Exception as e:
            self.log.error(f"stack pycells: {e}")

    def _pinLayer(self):
        """The layer the cells put their pins on, from the technology.

        ROUTE.pinlayer. It was a literal "M1" in the power path, which
        is the sky130 answer and silently the wrong rect on any
        technology whose primitives present pins anywhere else -- and
        wrong quietly, because getNodeAccessRects just returns nothing
        and the strap is skipped with an error about a missing pin.
        """
        from .trackmap import TrackMap
        return TrackMap(self).pin_layer or "M1"

    def _metalStack(self):
        """The technology's metal layers, bottom up."""
        from .trackmap import TrackMap
        return TrackMap(self).metal_stack()

    def _layerAbove(self, layer):
        """The next metal up from `layer`, or None at the top."""
        stack = self._metalStack()
        if layer in stack:
            i = stack.index(layer)
            if i + 1 < len(stack):
                return stack[i + 1]
        return None

    def _topLayerRunning(self, direction):
        """The highest routing layer that runs `direction` ("v"/"h")."""
        from .trackmap import TrackMap
        tm = TrackMap(self)
        stack = tm.metal_stack()
        wanted = [l for l in stack if tm.directions.get(l) == direction]
        return wanted[-1] if wanted else (stack[-1] if stack else None)

    def addPowerRing(self, layer:str, name:str, location:str="rtbl", widthmult:int=1, spacemult:int=10):
        self.log.info(f"addPowerRing(layer={layer}, name={name}, location={location}, widthmult={widthmult}, spacemult={spacemult})")
        #- The ring is as wide as a via up off its OWN layer, which is
        #- what a rail has to be able to carry. Cut.getInstance("M3","M4")
        #- gave the right number for a sky130 M1 ring by coincidence and
        #- nothing anywhere else.
        from .route import Route
        if Route.compat == "ciccreator":
            #- the reference sizes EVERY power ring off the M3-M4 2x2
            #- via, whatever layer the ring is on (addPowerRing)
            c = Cut.getInstance("M3", "M4", 2, 2)
        else:
            above = self._layerAbove(layer)
            c = Cut.getInstance(layer, above, 2, 2) if above else None
        if c is None:
            mw = Rules.getInstance().get(layer, "width") * widthmult
        else:
            mw = c.height()*widthmult
        xgrid = Rules.getInstance().get("ROUTE","horizontalgrid")*spacemult
        ygrid = Rules.getInstance().get("ROUTE","horizontalgrid")*spacemult
        rr = RouteRing(layer, name, self.getCopy(), location, ygrid, xgrid, mw)
        if rr:
            rail = f"power_{name}"
            self.named_rects[rail] = rr
            self.named_rects[f"RAIL_BOTTOM_{name}"] = rr.getPointer("bottom")
            self.named_rects[f"RAIL_TOP_{name}"] = rr.getPointer("top")
            self.named_rects[f"RAIL_LEFT_{name}"] = rr.getPointer("left")
            self.named_rects[f"RAIL_RIGHT_{name}"] = rr.getPointer("right")
            self.updatePort(name, rr.getDefault())
            self.add(rr)

    def addRouteRing(self, layer:str, name:str, location:str="rtbl", widthmult:int=1, spacemult:int=2, useGridForSpace:bool=True, straps=None, strap_gaps=None):
        self.log.info(f"addRouteRing(layer={layer}, name={name}, location={location}, widthmult={widthmult}, spacemult={spacemult}, useGridForSpace={useGridForSpace})")
        mw = Rules.getInstance().get(layer, "width")*widthmult
        if useGridForSpace:
            xgrid = Rules.getInstance().get("ROUTE","horizontalgrid")*spacemult + mw
            ygrid = Rules.getInstance().get("ROUTE","horizontalgrid")*spacemult + mw
        else:
            xgrid = Rules.getInstance().get(layer, "space")*spacemult + mw
            ygrid = Rules.getInstance().get(layer, "space")*spacemult + mw
        #- a bus name is a RING PER BIT (LayoutCell::expandBus,
        #- high to low). Each add grows the cell box, so the next
        #- bit's ring is drawn one grid further out -- the staggered
        #- Y<11:0> ladder on RG12TRIX1 is exactly this.
        m_bus = re.search(r"<(\d+):(\d+)>", name)
        if m_bus:
            hi, lo = int(m_bus.group(1)), int(m_bus.group(2))
            names = [re.sub(r"<.*>", f"<{i}>", name) for i in range(hi, lo - 1, -1)]
        else:
            names = [name]
        for n in names:
            rr = RouteRing(layer, n, self.getCopy(), location, ygrid, xgrid, mw, straps=straps, strap_gaps=strap_gaps)
            if rr:
                rail = f"rail_{n}"
                self.updatePort(n, rr.getDefault())
                self.named_rects[rail] = rr
                self.named_rects[f"rail_b_{n}"] = rr.getPointer("bottom")
                self.named_rects[f"rail_t_{n}"] = rr.getPointer("top")
                self.named_rects[f"rail_l_{n}"] = rr.getPointer("left")
                self.named_rects[f"rail_r_{n}"] = rr.getPointer("right")
                self.add(rr)

    def addChannelRoute(self, layer:str, name:str, channel:str, track:int=0,
                        widthmult:int=1, key:str=None):
        """A RouteRing variant lying ACROSS the cell on a channel track.

        The bar spans the full extent of the top-level cell at the
        given track of a channel registered by addRoutingChannel,
        and takes the channel's own direction: a horizontal channel
        (between rows) gets the classic horizontal bar, a vertical
        channel (a column) gets a vertical one, with the drops of
        addRouteConnection turning to match. It registers as
        ``rail_<name>`` exactly like a ring side, so
        addPowerConnection stretches pins to it, and it trims the
        same way: call trimChannelRoute after the connections are in
        and the bar pulls back to the outermost one.
        """
        self.log.info(f"addChannelRoute(layer={layer}, name={name}, "
                      f"channel={channel}, track={track})")
        coord = self.channelTrackCoord(channel, track)
        if coord is None:
            return None
        ch = self.routingChannel(channel)
        horizontal = True if ch is None else bool(ch[2])
        mw = Rules.getInstance().get(layer, "width") * widthmult
        from .routering import ChannelRoute
        if horizontal:
            cr = ChannelRoute(layer, name, int(self.x1), int(self.x2),
                              int(coord), int(mw))
        else:
            cr = ChannelRoute(layer, name, int(self.y1), int(self.y2),
                              int(coord), int(mw), horizontal=False)
        #- keyed: one net may own several bars -- a segment per track,
        #- bridged where the traffic wants -- and each is addressed by
        #- its key. The unkeyed call keeps the ring-compatible name.
        key = key or name
        if key == name:
            self.updatePort(name, cr.getDefault())
        self.named_rects[f"rail_{key}"] = cr
        self.add(cr)
        return cr

    def addChannelBridge(self, name:str, key_a:str, key_b:str,
                         layer:str="M2", x:int=None):
        """Join two ChannelRoutes of one net inside the channel.

        A vertical on ``layer`` between the two bars, cut at each. By
        default it stands at the middle of the bars' x overlap; pass
        ``x`` (e.g. a channelTrackCoord of a vertical channel) to
        place it. On a layer other than the bars' own it crosses any
        bar between them; on the same layer it must not have to.
        """
        a = self.named_rects.get(f"rail_{key_a}")
        b = self.named_rects.get(f"rail_{key_b}")
        if a is None or b is None:
            self.log.error(f"addChannelBridge: missing rail {key_a} or {key_b}")
            return
        ra, rb = a.getDefault(), b.getDefault()
        if x is None:
            lo = max(ra.x1, rb.x1)
            hi = min(ra.x2, rb.x2)
            if lo > hi:
                self.log.error(f"addChannelBridge: bars of {name} do not overlap; pass x")
                return
            x = (lo + hi) / 2
        rules = Rules.getInstance()
        w = rules.get(layer, "width")
        from .rect import VerticalRectangleFromTo
        from .cut import Cut
        v = VerticalRectangleFromTo(layer, int(x - w / 2),
                                    int(ra.centerY()), int(rb.centerY()),
                                    int(w))
        v.net = name
        a.add(v)
        for rail, ring in ((ra, a), (rb, b)):
            if layer == rail.layer:
                continue
            #- the largest array the rail can hold, not a lone cut. A
            #- 1x1 between two supply rings is one contact carrying a
            #- ring's current, and it was typed here rather than chosen
            ct = self._fittedCut(rail, layer)
            if ct is None:
                ct = Cut.getInstance(layer, rail.layer, 1, 1)
            if ct is None:
                ct = Cut.getInstance(rail.layer, layer, 1, 1)
            if ct is not None:
                ct.moveCenter(int(x), int(rail.centerY()))
                ring.add(ct)
        return v

    def addRailConnection(self, name:str, includeInstances:str="",
                          location:str="t", layer:str="M2",
                          excludeInstances:str="", align:str="center",
                          cuts:int=2, key:str=None, pin_cut:bool=True,
                          cut_shape:str="auto"):
        """Drop a net's pins onto its rail -- ChannelRoute or ring.

        NOT addRouteConnection, which is a DIFFERENT method with a
        different signature (path, includeInstances, layer, location,
        options) that classic pycells call. This one was named that
        too, and since Python keeps the second definition of a name it
        silently shadowed the first: every existing caller had its
        layer read as a location and its location as a layer, so the
        drops never landed and the net came out open. LELOTEMP_CMP
        went from LVS clean to ten split nets on that alone.

        The signal sibling of addPowerConnection: where that stretches
        the pin's own rect on the pin layer (right for a supply pin
        facing its ring across guard), this drops a routing-width
        vertical on ``layer`` from each selected pin to the rail, with
        a via stack at the pin and one at the rail. ``align`` picks
        where on the pin the drop stands -- left, center, right -- 
        which is the dial that separates nets whose pins share a
        column.
        """
        rr_key = None
        for k in (f"rail_{key}" if key else None,
                  f"rail_{name}", f"power_{name}"):
            if k and k in self.named_rects:
                rr_key = k
                break
        if rr_key is None:
            self.log.error(f"addRouteConnection: no rail for {name}")
            return
        routering = self.named_rects[rr_key]
        rail = routering.get(location)
        if rail is None:
            return
        #- ONE drop per instance, on the instance's PORT for the net:
        #- the port is the published contract, where the access-rect
        #- list also carries duplicate subports, one of which stood at
        #- a stale position and dropped a via stack into a foreign bar
        #- (measured: the whole powerdown family merged).
        rects = []
        import re as _re
        for inst in self.iterInstances():
            inm = getattr(inst, "instanceName", "")
            if includeInstances and not _re.search(includeInstances, inm):
                continue
            if excludeInstances and _re.search(excludeInstances, inm):
                continue
            p = getattr(inst, "instancePorts", {}).get(name)
            r = p.get() if p is not None and hasattr(p, "get") else None
            if r is not None:
                rects.append(r)
        if not rects:
            rects = self.getNodeAccessRects(name, self._pinLayer(),
                                            includeInstances=includeInstances,
                                            excludeInstances=excludeInstances)
        rules = Rules.getInstance()
        w = rules.get(layer, "width")
        from .cut import Cut
        from .rect import VerticalRectangleFromTo, HorizontalRectangleFromTo
        if not hasattr(self, "_drop_rects"):
            self._drop_rects = []
        #- the drop turns with the rail: a horizontal bar takes
        #- vertical drops (align picks the x on the pin), a vertical
        #- bar takes horizontal ones (align top/bottom/center picks
        #- the y)
        if rail.height() > rail.width():
            for r in rects:
                if align == "top":
                    y = r.y2 - w / 2
                elif align == "bottom":
                    y = r.y1 + w / 2
                else:
                    y = r.centerY()
                drop = HorizontalRectangleFromTo(layer, int(r.centerX()),
                                                 int(rail.centerX()),
                                                 int(y - w / 2), int(w))
                drop.net = name
                routering.add(drop)
                self._drop_rects.append(drop)
                ends = ((r, r.centerX(), False),
                        (rail, rail.centerX(), True))
                if not pin_cut:
                    ends = ends[1:]
                for target, xc, at_rail in ends:
                    if layer == target.layer:
                        continue
                    cs = Cut.getCutsForRects(layer, [target.getCopy()],
                                             cuts, 1, True)
                    if cs:
                        ct = cs[0]
                        half = ct.height() / 2
                        if at_rail:
                            yc = y
                        elif align == "top":
                            yc = target.y2 - half
                        elif align == "bottom":
                            yc = target.y1 + half
                        else:
                            lo, hi = target.y1 + half, target.y2 - half
                            yc = y if lo > hi else min(max(y, lo), hi)
                        ct.moveCenter(int(xc), int(yc))
                        routering.add(ct)
            return
        obstacles = self._dropObstacles(name)
        for r in rects:
            if align == "left":
                x = r.x1 + w / 2
            elif align == "right":
                x = r.x2 - w / 2
            else:
                x = r.centerX()
            #- A LANE THAT IS FREE. The drop is a straight vertical from
            #- the pin to the rail, so in a stack where another net's
            #- pin or wire lies between them the requested lane can run
            #- straight through it (REY_PLL_ROSC_BIAS's trim stack: RT0
            #- and RT2 climbing past RT1's own via). The requested lane is
            #- the DESIGN's decision, so it stands unless it breaks the
            #- design rule, `minspace`; otherwise scan the pin's width,
            #- and a narrower cut shape, for the first that keeps the
            #- layer's `space`. That one is the routing pitch's, 0.3 um
            #- where the rule on met1 is 0.14, and asking the requested
            #- lane for it moved drops that were fine (LELOTEMP_OTAR:
            #- four at 0.24 to 0.28 um, and one had nowhere to go).
            shape = cut_shape
            built = self._buildDrop(name, layer, r, rail, x, w, cuts,
                                    shape, align, pin_cut)
            #- unattributed metal touching any of this net's pins is that
            #- pin's own via (REY_PLL_ROSC_STAGE: A's port via on xin's
            #- gate), not something to dodge
            mine = [o for o in obstacles if not o[2] and any(
                o[1].x1 <= q.x2 and o[1].x2 >= q.x1
                and o[1].y1 <= q.y2 and o[1].y2 >= q.y1 for q in rects)]
            if mine:
                ids = {id(o) for o in mine}
                obs_r = [o for o in obstacles if id(o) not in ids]
            else:
                obs_r = obstacles
            if self._dropCollides(built, obs_r, "minspace"):
                found = None
                step = max(1, int(w // 6))
                xs = sorted(range(int(r.x1 + w / 2), int(r.x2 - w / 2) + 1,
                                  step), key=lambda v: abs(v - x))
                for sh in ([cut_shape, "v"] if cut_shape != "v"
                           else ["v"]):
                    for xx in xs:
                        cand = self._buildDrop(name, layer, r, rail, xx, w,
                                               cuts, sh, "lane", pin_cut)
                        if not self._dropCollides(cand, obs_r):
                            found = (xx, sh, cand)
                            break
                        if __import__("os").environ.get(
                                "CICPY_DROP_DEBUG") == name:
                            d_, cl_ = cand
                            self.log.warning(
                                f"  lane {xx} {sh}: {self._lastDropHit} "
                                f"drop {int(d_.x1)},{int(d_.y1)},"
                                f"{int(d_.x2)},{int(d_.y2)} cuts "
                                + str([(int(c.x1), int(c.y1), int(c.x2),
                                        int(c.y2)) for c in cl_])
                                + f" rail {rail.layer} {int(rail.y1)}.."
                                f"{int(rail.y2)}")
                    if found:
                        break
                if found:
                    self.log.info(f"{name}: drop moved to x={found[0]} "
                                  f"({found[1]}): the requested lane was "
                                  f"not clear")
                    x, shape, built = found
                else:
                    #- no straight lane: SEARCH the drop, pin to rail,
                    #- over the cell's own track map, and draw what was
                    #- found with the vias the search checked
                    if self._searchDrop(name, r, rail, routering, layer):
                        continue
                    self.log.warning(f"{name}: no clear lane for the drop "
                                     f"at {int(r.centerX())},"
                                     f"{int(r.centerY())}; drawn as asked"
                                     f" (last in the way: "
                                     f"{getattr(self, '_lastDropHit', None)})")
            drop, cutlist = built
            routering.add(drop)
            self._drop_rects.append(drop)
            for ct in cutlist:
                #- ONE CUT PER SPOT ON A RAIL. Two drops of the net that
                #- reach the bar from either side at nearly one x each
                #- placed a cut, tens of nanometres apart, and the two
                #- merged into a via that is not a square (REY_PLL_CP's
                #- VCTRL: n_sink from below, p_src from above, via.1a).
                #- Within a cut and its space of one already there, the
                #- drop lands on that one instead, with a jog on its own
                #- layer to the cut's centre. The jog is as high as the
                #- cut's pad: a wire's width is a little less, and the
                #- step between them was a notch (met1.2 in
                #- REY_PLL_ROSC_STAGE's Y).
                if getattr(ct, "_at_rail", False):
                    near = self._railCutNear(routering, ct)
                    if near is not None:
                        jog = HorizontalRectangleFromTo(
                            layer, int(drop.centerX()),
                            int(near.centerX()),
                            int(near.y1), int(near.y2 - near.y1))
                        jog.net = name
                        routering.add(jog)
                        self._drop_rects.append(jog)
                        continue
                    routering._rail_cuts = getattr(
                        routering, "_rail_cuts", []) + [ct]
                routering.add(ct)
            #- what this call placed is in the way of the next drop
            obstacles.extend((g.layer, g, name) for g in [drop])
            for ct in cutlist:
                for L in getattr(ct, "_drop_layers", ()):
                    obstacles.append((L, ct, name))

    def _railCutNear(self, routering, ct):
        """A cut already on this rail within one cut and its space of
        `ct`, else None."""
        rules = Rules.getInstance()
        try:
            sp = max(int(rules.get(L, "space"))
                     for L in getattr(ct, "_drop_layers", ()))
        except Exception:
            sp = 0
        for o in getattr(routering, "_rail_cuts", []):
            if (int(o.x1) - sp < int(ct.x2) and int(ct.x1) - sp < int(o.x2)
                    and int(o.y1) - sp < int(ct.y2)
                    and int(ct.y1) - sp < int(o.y2)):
                return o
        return None

    def _searchDrop(self, name, r, rail, routering=None, layer="M2"):
        """Route one drop with the maze router, pin to rail. True when
        drawn.

        The search ends on the drop's own layer over the bar, not on the
        bar: a channel bar's centre line is not on the search grid, and
        a goal snapped beside it drew a zig-zag of short pieces (notches,
        met2.2) into it. From there a straight piece and one cut finish
        the drop on the bar's centre line, as a plain drop does.
        """
        from .trackmap import TrackMap
        from .mazerouter import MazeRouter, Blocked
        from .cut import Cut
        from .rect import VerticalRectangleFromTo
        try:
            tm = TrackMap(self, block_pins=True).build()
            #- a drop leaves its pin upward: no travel on the pin layer,
            #- where a subcell's device li is unattributed and tolerated
            #- (REY_PLL_ROSC_BIAS: XST's drop ran along li into xms1's
            #- VDD source)
            tm.pin_travel = ""
            rt = MazeRouter(tm, name, log=self.log)
            pin_layer = getattr(r, "layer", None) or self._pinLayer()
            start = (int(r.centerX()), int(r.centerY()), pin_layer)
            rt._own = [r, rail]
            nodes = None
            #- on the drop's layer first; on the bar's own layer when
            #- that has no way down
            for gl in dict.fromkeys((layer, rail.layer)):
                goal = (int(r.centerX()), int(rail.centerY()), gl)
                try:
                    nodes = rt.search(start, goal,
                                      rt.manhattan_heuristic(rt.snap(goal)))
                    break
                except Blocked as e:
                    last = e
            if nodes is None:
                raise last
        except Blocked as e:
            self.log.warning(f"{name}: drop search blocked: {e}")
            return False
        except Exception as e:
            self.log.warning(f"{name}: drop search failed: {e}")
            return False
        pth = self.path(name, pin_layer, [r], [rail])
        pth.via_chooser = rt.via_for_path
        pth.fromNodes(nodes, r, rail)
        #- THE PATH IS DRAWN AT ROUTE TIME, the drops now. A drop placed
        #- after this one in the same pass looked for its lane in a
        #- layout that did not have this route yet and ran straight
        #- through it (REY_PLL_ROSC_BIAS: VBP's drop through VG's
        #- searched jog, VG = VBP = XST at LVS). Its segments, and a
        #- pad where it changes layer, stand in until it is drawn.
        if not hasattr(self, "_drop_rects"):
            self._drop_rects = []
        rules = Rules.getInstance()
        for (x1, y1, l1), (x2, y2, l2) in zip(nodes, nodes[1:]):
            for L in dict.fromkeys((l1, l2)):
                try:
                    wl = int(rules.get(L, "width"))
                except Exception:
                    continue
                ax1, ax2 = sorted((int(x1), int(x2)))
                ay1, ay2 = sorted((int(y1), int(y2)))
                if l1 != l2:
                    #- a via: its pad, a cut's width either way
                    wl = 2 * wl
                    ax1 = ax2 = int(x1)
                    ay1 = ay2 = int(y1)
                seg = Rect(L, ax1 - wl // 2, ay1 - wl // 2,
                           ax2 - ax1 + wl, ay2 - ay1 + wl)
                seg.net = name
                self._drop_rects.append(seg)
        if routering is not None and nodes:
            gx, gy, gl = nodes[-1]
            wl = Rules.getInstance().get(gl, "width")
            ext = VerticalRectangleFromTo(gl, int(gx - wl / 2), int(gy),
                                          int(rail.centerY()), int(wl))
            ext.net = name
            routering.add(ext)
            if gl != rail.layer:
                cs = Cut.getCutsForRects(gl, [rail.getCopy()], 2, 1, True)
                if cs:
                    ct = cs[0]
                    ct.moveCenter(int(gx), int(rail.centerY()))
                    ct.net = name
                    routering.add(ct)
            #- the rail keeps only the stretch its connections reach
            #- (ChannelRoute.trim): this landing is one
            land = Rect(rail.layer, int(gx - wl / 2), int(rail.y1),
                        int(wl), int(rail.height()))
            land.net = name
            routering.add(land)
        self.log.info(f"{name}: drop at {start[0]},{start[1]} searched, "
                      f"{len(nodes)} nodes")
        return True

    def _buildDrop(self, name, layer, r, rail, x, w, cuts, cut_shape,
                   align, pin_cut):
        """The drop's wire and its cuts at lane x, not yet placed."""
        from .cut import Cut
        from .rect import VerticalRectangleFromTo
        drop = VerticalRectangleFromTo(layer, int(x - w / 2),
                                       int(r.centerY()),
                                       int(rail.centerY()), int(w))
        drop.net = name
        cutlist = []
        ends = ((r, r.centerY(), False), (rail, rail.centerY(), True))
        if not pin_cut:
            ends = ends[1:]
        for target, yc, at_rail in ends:
            if layer == target.layer:
                continue
            #- "auto" asks for cuts along the target's long side and lets
            #- getCutsForRects swap them to the rect's aspect; "v"/"h"
            #- force the direction so the same two cuts occupy the axis
            #- that has room
            hc, vc = (1, cuts) if cut_shape == "v" else (cuts, 1)
            cs = Cut.getCutsForRects(layer, [target.getCopy()], hc, vc,
                                     True,
                                     forceShape=cut_shape in ("v", "h"))
            if not cs:
                continue
            ct = cs[0]
            half = ct.width() / 2
            if at_rail:
                #- on the rail the cut starts under the wire and slides
                #- along the bar away from foreign drops crossing it
                xc = self._avoidForeignDrops(ct, x, yc, name,
                                             (layer, target.layer))
            elif align == "left":
                #- flush with the pin edge: a centred two-cut pad on a
                #- left-aligned wire overhangs into the next lane (li.3)
                xc = target.x1 + half
            elif align == "right":
                xc = target.x2 - half
            else:
                lo, hi = target.x1 + half, target.x2 - half
                xc = x if lo > hi else min(max(x, lo), hi)
            ct.moveCenter(int(xc), int(yc))
            ct._drop_layers = (layer, target.layer)
            ct._at_rail = at_rail
            #- the cut belongs to the net: the shape collector then
            #- attributes its body to it, and a later drop of the same net
            #- (one call per subcell instance) does not dodge it
            ct.net = name
            cutlist.append(ct)
        return drop, cutlist

    def _dropObstacles(self, name):
        """[(layer, rect, net)] of everything a drop of `name` must
        clear: other nets' metal and device metal, read off the
        layout as it stands (subcells' insides included)."""
        out = []
        try:
            rects = self._collectPhysicalRects()
        except Exception as e:
            self.log.warning(f"{name}: no obstacle map for drops: {e}")
            return out
        #- the cuts the rails and drops placed carry no net; the ring
        #- that holds each one says whose it is
        ring_of = {}

        def index(obj, ring):
            for ch in getattr(obj, "children", []) or []:
                if isinstance(ch, RouteRing):
                    index(ch, getattr(ch, "name", "") or ring)
                elif ring and not isinstance(ch, Rect):
                    ring_of[id(ch)] = ring
                    index(ch, ring)
                else:
                    index(ch, ring) if hasattr(ch, "children") else None
        index(self, "")
        #- the rails themselves are kept in named_rects, not always
        #- among the children
        for v in list(getattr(self, "named_rects", {}).values()):
            if isinstance(v, RouteRing):
                index(v, getattr(v, "name", "") or "")

        for o in rects:
            net = getattr(o, "net", "") or ""
            if not net:
                owner = ring_of.get(id(getattr(o, "parent", None)))
                if owner is not None:
                    #- a rail's or drop's own cut: that ring's net, and
                    #- never an obstacle of unknown origin
                    if owner == name:
                        continue
                    net = owner
            if net == name:
                continue
            if net or getattr(o, "device_metal", False):
                out.append((getattr(o, "layer", ""), o, net))
        for d in getattr(self, "_drop_rects", []):
            if (getattr(d, "net", "") or "") != name:
                out.append((d.layer, d, d.net))
        return out

    def _dropCollides(self, built, obstacles, rule="space"):
        """Does any part of a drop come within its layer's ``rule`` of
        another net's metal? A layer that states no ``minspace`` is
        held to its ``space``."""
        drop, cutlist = built
        geoms = [(drop.layer, drop)]
        for ct in cutlist:
            for L in getattr(ct, "_drop_layers", ()):
                geoms.append((L, ct))
        rules = Rules.getInstance()
        #- not on the pin layer: the pin's pad lands on the cell's own li,
        #- whose neighbours the cell was drawn to clear; what the lane
        #- has to dodge is other nets' wires and vias above it
        pin_layer = self._pinLayer()
        for L, g in geoms:
            if L == pin_layer:
                continue
            try:
                sp = rules.get(L, rule if rules.hasRule(L, rule)
                               else "space")
            except Exception:
                sp = 0
            gx1, gy1, gx2, gy2 = g.x1 - sp, g.y1 - sp, g.x2 + sp, g.y2 + sp
            for ol, o, _n in obstacles:
                if ol != L:
                    continue
                if o.x1 < gx2 and o.x2 > gx1 and o.y1 < gy2 and o.y2 > gy1:
                    self._lastDropHit = (L, _n, int(o.x1), int(o.y1),
                                         int(o.x2), int(o.y2),
                                         type(o).__name__)
                    return True
        return False

    def _avoidForeignDrops(self, ct, x:float, yc:float, net:str,
                           layers):
        """Slide a rail cut along the bar until its pads clear every
        other net's drop vertical crossing the trunk at that height.

        The window is bounded by pad-covers-wire: the wire must stay
        inside the cut's pad or the slide opens the net it serves."""
        from .gridcheck import gridFromRules
        rules = Rules.getInstance()
        half = ct.width() / 2
        w = rules.get(layers[0], "width")
        slack = max(0, half - w / 2)
        hh = ct.height() / 2
        obstacles = []
        for o in getattr(self, "_drop_rects", []):
            if getattr(o, "net", None) == net or o.layer not in layers:
                continue
            if o.y1 > yc + hh or o.y2 < yc - hh:
                continue
            obstacles.append((o, rules.get(o.layer, "space")))

        def clear(xc):
            for o, sp in obstacles:
                if xc + half + sp > o.x1 and xc - half - sp < o.x2:
                    return False
            return True

        if clear(x) or not obstacles:
            return x
        #- four grid steps at a time: fine enough to find the gap, and
        #- on the grid
        step = 4 * (gridFromRules(rules) or 1)
        d = step
        while d <= slack:
            for xc in (x - d, x + d):
                if clear(xc):
                    return xc
            d += step
        return x

    def trimChannelRoute(self, name:str, ends:str="lr"):
        cr = self.named_rects.get(f"rail_{name}")
        if cr is not None and hasattr(cr, "trim"):
            cr.trim(ends)
            #- the port took a copy of the untrimmed bar at creation;
            #- refresh it or the cell advertises a full-width pin the
            #- metal no longer backs
            self.updatePort(name, cr.getDefault())

    def addRouteGroup(self, net: str) -> "RouteGroup":
        """Return a chainable ``RouteGroup`` builder for ``net``.

        See ``cicpy.core.routegroup`` for usage. The builder composes the
        existing routing primitives — calling this and not invoking any
        builder methods is a no-op."""
        return RouteGroup(self, net)

    def getInstanceFromInstanceName(self, instanceName:str):
        for i in self.iterInstances():
            if getattr(i, 'instanceName', '') == instanceName:
                return i
        return None



    def fromJson(self,o):
        super().fromJson(o)
        self.updateBoundingRect()
        if("useHalfHeight" in o):
            self.useHalfHeight = o["useHalfHeight"]
        if("alternateGroup" in o):
            self.alternateGroup = o["alternateGroup"]
        if("noPowerRoute" in o):
            self.noPowerRoute = o["noPowerRoute"]
        self.guiHierarchy = o.get("cellgroups", o.get("guiHierarchy", [])) or []

    def _shortSignature(self):
        """Set of net-name frozensets, one per multi net short component."""
        result = self.checkConnectivity()
        return {frozenset(s.get("nets", [])) for s in result.get("shorts", [])
                if len(s.get("nets", [])) > 1}

    def route(self):
        """Route all routes in this layout cell.

        With strict_route set, connectivity is checked after every single
        route, and a route that introduces a new short stops the flow on
        the spot with the offending command and callsite in the message.
        Finding the guilty route at the end is possible but painful, so
        the default of the sch2mag --strict flow is to not proceed when
        something is wrong.
        """
        strict = getattr(self, "strict_route", False)
        baseline = self._shortSignature() if strict else set()
        if strict and baseline:
            nets = "; ".join(",".join(sorted(s)) for s in baseline)
            raise RuntimeError(
                f"placement is already shorted before routing: {nets}. "
                "Fix the placement first, a route check cannot pass on top "
                "of a shorted placement")
        for r in self.routes:
            if r.isRoute() and not getattr(r, '_pre_routed', False):
                #- NAME THE ROUTE THAT RAISES. A technology error --
                #- "could not create cut from 1 to M5" -- says nothing
                #- about WHICH of a hundred routes asked for it, and
                #- the answer is usually the one just added.
                try:
                    r.route()
                except Exception as e:
                    self.log.error(
                        f"route failed on {type(r).__name__} "
                        f"net={getattr(r, 'net', '?')} "
                        f"layer={getattr(r, 'routeLayer', '?')!r} "
                        f"type={getattr(r, 'route_', '?')!r}: {e}")
                    raise
                if strict:
                    now = self._shortSignature()
                    fresh = now - baseline
                    if fresh:
                        nets = "; ".join(",".join(sorted(s)) for s in fresh)
                        cmd = getattr(r, "debug_command", "") or getattr(r, "name", "?")
                        site = getattr(r, "debug_callsite", "")
                        raise RuntimeError(
                            f"route created a short ({nets}): {cmd}"
                            + (f" at {site}" if site else ""))

    def paint(self):
        """Paint the cell - route power if needed"""
        if not self.noPowerRoute:
            self.routePower()
        
        # Call parent paint (currently empty but following C++ structure)
        super().paint()
    
    def routePower(self):
        """Route power rails"""
        self.addPowerRoute("AVDD", "NCH|DMY")
        self.addPowerRoute("AVSS", "PCH|DMY")
        pass
    
    def addPowerRoute(self, net: str, excludeInstances: str):
        """Add power route for a net, excluding certain instances"""
        # Find rectangles for this net, filtering out B/G/BULKP/BULKN ports
        foundrects = self.findRectanglesByNode(net, "^(B|G|BULKP|BULKN)$", "")
        
        rects = []
        for r in foundrects:
            parent = r.parent
            if parent and parent.isCell():
                skip = False
                
                if excludeInstances != "" and parent.isInstance():
                    lname = parent.name
                    instName = getattr(parent, 'instanceName', '')
                    if re.search(excludeInstances, lname):
                        skip = True
                    if re.search(excludeInstances, instName):
                        skip = True
                
                if not skip:
                    rects.append(r)
            else:
                rects.append(r)
        
        # TODO: If there are multiple rectangles horizontally this
        # method makes a sheet, should really make it better
        if len(rects) > 0:
            from .cut import Cut
            #- A power sheet spans the cell top to bottom, so it belongs
            #- on the highest layer the technology runs VERTICALLY. That
            #- is M4 in sky130 here, which is what this used to say
            #- outright -- and what ciccreator still says: its
            #- addPowerRoute hardcodes M4, and compiled cells match it.
            from .route import Route
            if Route.compat == "ciccreator":
                sheet = "M4"
            else:
                sheet = self._topLayerRunning("v")
            if sheet is None:
                self.log.warning(
                    f"addPowerRoute({net}): the technology declares no "
                    f"vertical routing layer; not routing")
                return
            #- the reference's call is the plain 4-arg form: no fitting
            #- chain (even PROBING an alternative creates its cut cell,
            #- which the writer then emits as a cell nothing places)
            from .route import Route
            _follow = Route.compat != "ciccreator"
            cuts = Cut.getCutsForRects(sheet, rects, 2, 1,
                                       landingFollowsCut=_follow)
            rp = None

            if len(cuts) > 0:
                r_bound = Cell.calcBoundingRectFromList(cuts, False)
                r_bound.setTop(self.top())
                r_bound.setBottom(self.bottom())
                for cut in cuts:
                    self.add(cut)
                rp = Rect(sheet, r_bound.x1, r_bound.y1, r_bound.width(), r_bound.height())
            else:
                r_bound = Cell.calcBoundingRectFromList(rects, False)
                r_bound.setTop(self.top())
                r_bound.setBottom(self.bottom())
                rp = Rect(sheet, r_bound.x1, r_bound.y1, r_bound.width(), r_bound.height())

            if rp:
                self.add(rp)
                if net in self.ports:
                    p = self.ports[net]
                    p.set(rp)

    def findRectanglesByNode(self,node:str,filterChild:str=None,matchInstance:str=None):
        rects = list()
        for i in self.iterInstances():
            if(matchInstance is not None):
                if(not re.search(matchInstance,i.name)): continue

            childRects = i.findRectanglesByNode(node,filterChild)
            for r in childRects:
                rects.append(r)
        return rects


    def trimRouteRing(self, path, location=None, whichEndToTrim=None):
        """Trim a ring's named side back to the extent of its routes.

        (path, location, end) or one JSON array of the three -- the
        object-file form and the C++ overloads both land here.
        """
        if isinstance(path, list):
            if len(path) < 3:
                self.log.error("trimRouteRing needs (path, location, end)")
                return
            path, location, whichEndToTrim = path[0], path[1], path[2]
        for r in self.children:
            if r is None or not r.isType("RouteRing"):
                continue
            if re.search(path, r.name):
                r.trimRouteRing(location, whichEndToTrim)

    def addAllPorts(self):
        self.log.info(f"addAllPorts()")
        if(self.subckt is None): return
        nodes = self.subckt.nodes

        #- "^B$": a BULK terminal is wired by construction -- substrate
        #- taps, well ties -- not by a wire to a published pin, so the
        #- C++ has always excluded child ports named B here and no .cic
        #- ciccreator ever wrote publishes one. A node whose only rects
        #- were bulk pins then reports 'No rects found', exactly as the
        #- C++ does.
        #-
        #- COMPILE FLOW ONLY. spi2mag's decap subcells carry VSS on
        #- nothing but the cap cells' B pins; filtering those out
        #- dropped the VSS rail and port and floated the whole array's
        #- bulk (LVS INCORRECT through three levels of lelo_temp).
        from .route import Route
        filterChild = "^B$" if Route.compat == "ciccreator" else ""
        for node in nodes:
            if(node in self.ports): continue
            rects = self.findRectanglesByNode("^" + node + "$",filterChild,None)
            if(len(rects) > 0):
                self.updatePort(node,rects[0])
            else:
                self.log.warning(r"No rects found on " + node)

    def fromJson(self,o):
        super().fromJson(o)

        if("alternateGroup" in o):
            self.alternateGroup = o["alternateGroup"]

        if("useHalfHeight" in o):
            self.useHalfHeight = o["useHalfHeight"]

        if("noPowerRoute" in o):
            self.noPowerRoute = o["noPowerRoute"]

        if("boundaryIgnoreRouting" in o):
            self.setBoundaryIgnoreRouting(o["boundaryIgnoreRouting"])

        self.guiHierarchy = o.get("cellgroups", o.get("guiHierarchy", [])) or []

        if("meta" in o):
            self.meta = o["meta"]

        if("graph" in o):
            self.graph = o["graph"]

    def addMazeRoute(self, regex, layer="", layers=None, width=None,
                     rects=None, excludeInstances="", includeInstances="",
                     includeGroups=""):
        """Route a net with the SEARCH instead of a lane plan.

        For the top of a hierarchy, where the alternative is a hand
        story per net and the lane budget is held in the designer's
        head. The search knows what is in the way -- other nets' wires
        AND their pins -- and it runs when the cell is drawn, so
        everything the design has already told is metal it can see.

        `layers` narrows the stack and across placed blocks it usually
        must: left to the technology's chain the search will run a
        vertical the length of the cell on the pin layer, which is the
        supply layer. ["M3", "M4"] is the shape that works in sky130.

        One route per matching net; the net's access rects are chained
        in x order, so a three pin net is two searches and the second
        may land on what the first drew.
        """
        from .mazerouter import MazeRoute
        #- NAMED RECTS BEAT DISCOVERED ONES for a route between placed
        #- blocks. getNodeAccessRects answers with every rect the net
        #- touches, and at the top of a hierarchy that includes metal
        #- inside the blocks -- the search then starts somewhere the
        #- block has already walled in and cannot leave (measured:
        #- reached 1 node, from an internal rect 18 um below the
        #- published port). What a block offers its neighbours is its
        #- PORT, and the design already knows which one.
        given = [r for r in (rects or []) if r is not None]
        for node in list(self.nodeGraphList):
            if not re.search(regex, node):
                continue
            if given:
                found = list(given)
            else:
                found = self.getNodeAccessRects(
                    node, layer, includeInstances=includeInstances,
                    excludeInstances=excludeInstances,
                    includeGroups=includeGroups)
                found = [r for r in found if r is not None]
            if len(found) < 2:
                self.log.error(f"addMazeRoute({node}): {len(found)} access "
                               f"rect(s) on {layer or 'any layer'}, need 2")
                continue
            found.sort(key=lambda r: (int(r.x1), int(r.y1)))
            self.log.info(f"addMazeRoute(net={node}, layer={layer}, "
                          f"layers={layers}, rects={len(found)})")
            mr = MazeRoute(node, layer, found, layers=layers, width=width)
            #- Route.__init__ wants a layer name for routeLayer; the
            #- SEARCH wants none unless the design said one.
            mr.routeLayer = layer or getattr(found[0], "layer", "")
            mr.layoutcell = self
            self.routes.append(mr)

    def addConnectivityRoute(self,layer,regex, routeType, options, cuts, excludeInstances, includeInstances, includeGroups=""):
        #- named channels work here too. They did not, and the failure
        #- was silent: the option string was passed through untouched,
        #- so vchannel/vtrack looked accepted and every route in a column
        #- still took the spine its own pins implied. Five ladder nets
        #- asked for five tracks and landed on one.
        options = self._resolveChannelOptions(options)
        options = self._withCuts(options, cuts)
        self.log.info(f"addConnectivityRoute(layer={layer}, regex={regex}, routeType={routeType}, options={options}, cuts={cuts}, excludeInstances={excludeInstances}, includeInstances={includeInstances}, includeGroups={includeGroups})")
        prefer_anymetal = bool(re.search(r"anymetal(,|\s+|$)", options or ""))
        for node in list(self.nodeGraphList):
            if not re.search(regex, node):
                continue
            log = logging.getLogger("LayoutCell")
            log.info(f"addConnectivityRoute: node={node}")
            g = self.nodeGraph.get(node)
            if g is None:
                continue
            rects = self.getNodeAccessRects(node, layer, includeInstances=includeInstances, excludeInstances=excludeInstances, includeGroups=includeGroups, anymetal=prefer_anymetal, options=options)
            if len(rects) == 0:
                self.log.error(f"Could not find rectangles on {node} {regex} {len(rects)}")
                continue
            try:
                from .route import Route
                empty = list()
#log.info(f"addConnectivityRoute: empty={empty}, rects={rects}")
                r = Route(node, layer, empty, rects, options, routeType)
                self._annotateRoute(r, "addConnectivityRoute", {
                    "layer": layer,
                    "regex": regex,
                    "routeType": routeType,
                    "options": options,
                    "cuts": cuts,
                    "excludeInstances": excludeInstances,
                    "includeInstances": includeInstances,
                    "includeGroups": includeGroups,
                    "node": node,
                })
                log.info(f"addConnectivityRoute: r={r}")
                self.add(r)
            except Exception as e:
                log.error(f"addConnectivityRoute: Exception={e}")
                for rr in rects:
                    self.add(rr.getCopy(layer))

    def addOrthogonalRouteFromRects(self, net, verticalLayer, horizontalLayer, rects, options="", cuts=2):
        self.log.info(
            f"addOrthogonalRouteFromRects(net={net}, verticalLayer={verticalLayer}, horizontalLayer={horizontalLayer}, options={options}, cuts={cuts}, rects={len(rects or [])})"
        )
        if not rects:
            self.log.error(f"Could not find rectangles on {net} explicit rect list")
            return None
        from .route import OrthogonalLayerRoute
        r = OrthogonalLayerRoute(net, verticalLayer, horizontalLayer, rects, options, cuts=cuts)
        self._annotateRoute(r, "addOrthogonalRouteFromRects", {
            "net": net,
            "verticalLayer": verticalLayer,
            "horizontalLayer": horizontalLayer,
            "options": options,
            "cuts": cuts,
            "rect_count": len(rects or []),
        })
        self.add(r)
        r.route()
        return r

    def path(self, net, layer, start=None, stop=None, options="",
             includeInstances="", excludeInstances="",
             includeGroups="", width=None):
        """A route told as a story: anchored steps, spelled `~`.

        The twelfth shape, beside the eleven ASCII ones -- additive, so
        nothing that works today can change. Use it where the canned
        shapes ran out, which is exactly the set of nets the maze
        router currently abandons as "not a shape route.py can draw".

            p = cell.path("VBP", "M1", startRects, stopRects)
            p.start(); p.up(); p.movex(p.tab_lane()); p.trunk()
            p.down(); p.end()

        Registered and routed like any other route -- see core/path.py.
        """
        from .path import Path
        if start is None and stop is None:
            #- SCOPED like addConnectivityRoute: the same collector, the
            #- same include/exclude, so a story decomposes a net the way
            #- a design already does -- one route for the gates, one for
            #- the drains -- instead of forcing every pin onto one rail.
            stop = self.getNodeAccessRects(
                net, layer, includeInstances=includeInstances,
                excludeInstances=excludeInstances,
                includeGroups=includeGroups, options=options)
            if not stop:
                self.log.error(f"path: no rectangles on {net}")
        p = Path(net, layer, start, stop, options, width=width)
        p.layoutcell = self
        self.add(p)
        return p

    def bus(self, nets, layer, starts=None, stops=None, options="",
            lanes=1):
        """Several nets told as one story -- see core/bus.py.

            b = cell.bus(nets, "M5", starts=pins)
            b.start()
            b.movey(b.track("cband", 2))
            b.movex(b.track("dband", 1))
            p = b.member(nets[0])        # and on alone from here

        A Bus IS a Path, so it is registered and routed like any other
        route; each member is a Path in its own right, which is what
        lets a bundle break up where the nets stop agreeing.
        """
        from .bus import Bus
        b = Bus(nets, layer, starts, stops, options, lanes)
        b.layoutcell = self
        #- THE MEMBERS ARE THE ROUTES. The Bus tells the story; what
        #- the cell holds is one Path per net, like any other route.
        for m in b.members:
            m.layoutcell = self
            self.add(m)
        return b

    def addRoutingChannel(self, name, lo, hi, horizontal=True):
        """Name the gap the placement opened, so routes can aim at it.

        A route may not carry coordinates: the same pycell has to hold
        for another technology and for a resize, where every number
        moves. What does not move is the *structure* -- there is a
        channel between these two rows, and a net crosses on the third
        track of it. So the placement registers the gap it just made,
        in whatever units that technology produced, and routes refer to
        it by name and index.

        The registration itself carries the only numbers, and they come
        from the placement that just ran, so they are whatever this
        technology produced.

        Call from afterPlace with the group extents::

            channel_lo = nmos.y2
            channel_hi = pmos.y1
            layout.addRoutingChannel("mid", channel_lo, channel_hi)

        and route with ``"channel=mid,ctrack=3"``.
        """
        if not hasattr(self, "_routing_channels"):
            self._routing_channels = {}
        self._routing_channels[name] = (lo, hi, horizontal)
        self.log.info(
            f"addRoutingChannel({name}, {lo}, {hi}, "
            f"{'horizontal' if horizontal else 'vertical'})")
        return self

    def addBlockChannel(self, name, inst, layer, span=None, near=None,
                        horizontal=False, minwidth=None, net=None):
        """Name a corridor ACROSS a placed block, measured off it.

        `addRoutingChannel` names the gap a placement opened, which the
        placement knows. This names the gap a BLOCK leaves, which only
        the block knows -- and which a route over it has to have. The
        alternative is what it replaces: `inst.x1 + 40000`, a number
        that is this technology, this floorplan and this day.

        The block is asked through its block view (`freeColumns` /
        `freeRows`), so a block made of cells answers for the metal its
        children own. `span` is the stretch the route actually needs
        clear -- a riser from a pin to the block's top needs nothing
        below the pin -- and `near` picks the corridor closest to a
        coordinate, which is usually the pin the route is leaving.
        Without `near` the widest one wins.

        `net` is the net the corridor is FOR, and its own metal inside
        the block is not counted against it -- a riser that lands on
        its own rung is connected, not shorted. Without it the
        question is net-blind, and a block that routes one of its own
        nets clear across itself answers "no corridor" to everybody,
        that net included.

        Returns the (lo, hi) registered, in this cell's frame, or None
        if the block has no corridor that fits.
        """
        cell = (getattr(inst, "layoutcell", None)
                or getattr(inst, "_cell_obj", None))
        if cell is None:
            self.log.error(f"addBlockChannel({name}): {inst} has no cell")
            return None
        #- the block's own frame, and back again: an instance maps its
        #- cell's origin to its position, so a span in the cell is the
        #- same span shifted -- and mirrored, if it is.
        if horizontal:
            org, corg, size = int(inst.y1), int(cell.y1), int(cell.y2) - int(cell.y1)
            mirrored = getattr(inst, "angle", "") == "MX"
        else:
            org, corg, size = int(inst.x1), int(cell.x1), int(cell.x2) - int(cell.x1)
            mirrored = getattr(inst, "angle", "") == "MY"
        local = span
        if span is not None:
            #- the span comes in this cell's frame; ask the block in
            #- its own. The axis it is measured ON is the other one.
            if horizontal:
                o, c = int(inst.x1), int(cell.x1)
            else:
                o, c = int(inst.y1), int(cell.y1)
            local = (int(span[0]) - o + c, int(span[1]) - o + c)

        free = (cell.freeRows(layer, local, minwidth, net=net) if horizontal
                else cell.freeColumns(layer, local, minwidth, net=net))
        if mirrored:
            far = corg + size
            free = [(far - b, far - a) for a, b in free]
        free = [(org + a - corg, org + b - corg) for a, b in free]
        if not free:
            #- SAY WHAT IS IN THE WAY. "no corridor" sends the reader
            #- to the floorplan; the widest obstacles send them to the
            #- block that drew them, which is where the fix is.
            try:
                wide = sorted(
                    ((int(r.x2) - int(r.x1), getattr(r, "net", "") or "?")
                     for r in cell.flatMetal()
                     if getattr(r, "layer", "") == layer),
                    reverse=True)[:4]
                why = ", ".join(f"{n}:{w}" for w, n in wide)
                #- and what a corridor of ANY width would have been:
                #- "none at all" and "none wide enough" are different
                #- faults with different fixes.
                any_ = (cell.freeRows(layer, local, 1, net=net) if horizontal
                        else cell.freeColumns(layer, local, 1, net=net))
                from .rules import Rules as _Ru
                _r = _Ru.getInstance()
                eff = minwidth if minwidth is not None else (
                    int(_r.get(layer, "width"))
                    + 2 * int(_r.get(layer, "space")))
                why += (f"; ignoring minwidth={eff}: ") + (
                    ", ".join(f"{a}..{b}({b - a})" for a, b in any_[:6])
                    or "nothing")
                import os as _os
                if _os.environ.get("CICPY_WHYBLOCK"):
                    lo_, hi_ = [int(v) for v in
                                _os.environ["CICPY_WHYBLOCK"].split(":")]
                    for r in cell.flatMetal():
                        if getattr(r, "layer", "") != layer:
                            continue
                        if int(r.x2) <= lo_ or int(r.x1) >= hi_:
                            continue
                        self.log.error(
                            f"   block x={int(r.x1)}..{int(r.x2)} "
                            f"y={int(r.y1)}..{int(r.y2)} "
                            f"net={getattr(r, 'net', None)!r} "
                            f"name={getattr(r, 'name', None)!r} "
                            f"port={getattr(r, 'isPort', lambda: '?')()!r}")
            except Exception:
                why = "?"
            self.log.error(f"addBlockChannel({name}): {cell.name} has no "
                           f"free {layer} corridor over {span}"
                           + (f" for {net}" if net else "")
                           + f"; widest {layer} there: {why}")
            return None
        if near is not None:
            near = int(near)
            pick = min(free, key=lambda s: 0 if s[0] <= near <= s[1]
                       else min(abs(s[0] - near), abs(s[1] - near)))
        else:
            pick = max(free, key=lambda s: s[1] - s[0])
        self.addRoutingChannel(name, pick[0], pick[1], horizontal=horizontal)
        return pick

    def routingChannel(self, name):
        return getattr(self, "_routing_channels", {}).get(name)

    def channelTrackNear(self, name, coord, layer=None):
        """The index of this channel's lane closest to `coord`.

        A corridor measured off a block can be the width of the block,
        and then "track 1" is its far edge -- nowhere near the pin the
        route is leaving. What the story means is "the lane beside
        this pin", and the pin is the spec: pass its coordinate and
        get the index back, so the number in the story stays a count
        of LANES from there.
        """
        ch = self.routingChannel(name)
        if ch is None:
            self.log.error(f"channelTrackNear: no channel {name!r}")
            return 0
        lo, hi, _horizontal = ch
        #- the SAME ruler channelTrackCoord uses, or the index would
        #- not name the lane it comes back as
        pitch = self._lanePitch(layer)
        if not pitch:
            return 0
        i = int(round((int(coord) - min(lo, hi)) / pitch - 0.5))
        return max(0, min(i, int(abs(hi - lo) // pitch) - 1))

    def channelTrackCoord(self, name, index, layer=None):
        """The coordinate of track `index` inside a named channel.

        A TRACK IS ONE LEGAL LANE: the pitch is `width + space` for the
        metal that will ride it, so track N and track N+1 are the
        closest two wires the technology allows and consecutive indices
        are consecutive lanes.

        It used to be `ROUTE.horizontalgrid`/`verticalgrid`, which is
        the SEARCH grid and finer than a lane -- the maze router says
        so itself (`mazerouter.clearance`: "THE TRACK GRID IS FINER
        THAN THAT... Two nets on ADJACENT tracks abut exactly and
        short"). So a design could not use consecutive indices, and
        both hierarchical designs had been hand-compensating: every
        `track:` in them was even, with a comment explaining that
        channel tracks go two apart. On a horizontal channel two apart
        was 8000 against a legal 6000 and wasted a third of every lane.

        `layer` names the metal when the caller knows it. Otherwise the
        widest lane in the stack is used, so an index is legal for
        whatever ends up riding it -- a channel carries bars and drops
        on several layers, and a track that is only legal for the
        thinnest of them is a short waiting for the design to change
        one `bar_layer`.
        """
        ch = self.routingChannel(name)
        if ch is None:
            self.log.error(f"no routing channel named {name}")
            return None
        lo, hi, horizontal = ch
        pitch = self._lanePitch(layer)
        n = max(1, int((hi - lo) // pitch))
        if index >= n:
            self.log.warning(
                f"channel {name} has {n} tracks, asked for {index}")
        return lo + (index + 0.5) * pitch

    def _lanePitch(self, layer=None):
        """One legal lane, centre to centre: `width + space`.

        The ruler the framework already uses where it gets this right
        -- `mazerouter.clearance()` is width + space, `via_is_free`'s
        margin is space + width//2. Without `layer`, the widest lane in
        the metal stack, which is legal for every layer.
        """
        rules = Rules.getInstance()

        def lane(l):
            return int(rules.get(l, "width")) + int(rules.get(l, "space"))

        if layer:
            try:
                return lane(layer)
            except Exception:
                pass
        widest = 0
        for l in self._metalStack():
            try:
                widest = max(widest, lane(l))
            except Exception:
                continue
        if widest:
            return widest
        #- no metal stack to read: the search grid is the only number
        #- left, and it is at least a number
        return int(rules.get("ROUTE", "horizontalgrid"))

    @staticmethod
    def _withCuts(options, cuts):
        """Say the caller's cut count in the options, where route.py
        reads it.

        `cuts` reached the debug annotation and nothing else -- it was
        never passed to Route -- so every design that typed a number
        here was writing a comment, and route.py's own default (2x1)
        decided. The parameter says what it means now; an explicit
        `<N>cuts` in the options still wins, because that is the
        narrower statement.

        `cuts=0` says NOTHING and leaves route.py's default alone. The
        router's own calls use it: they were written to pass 1 when the
        parameter was dead, and a live 1 is a lone via -- exactly the
        rule-2 violation the parameter was made honest to prevent.
        """
        if not cuts or re.search(r"\d+cuts", options or ""):
            return options
        return (options + "," if options else "") + f"{int(cuts)}cuts"

    def _resolveChannelOptions(self, options):
        """Turn channel names into this run's coordinates.

        A route names structure, not numbers::

            "hchannel=mid,htrack=5"     the bar, in the gap between rows
            "vchannel=bias,vtrack=2"    the trunk, inside a column

        and both may appear together. The numbers are computed here,
        where the placement is known, so the pycell survives a resize
        and a change of technology. ``channel=``/``ctrack=`` is accepted
        as a shorthand when the channel's own direction says which one
        is meant.
        """
        if not options:
            return options
        import re as _re
        for prefix, tname in (("hchannel", "htrack"),
                              ("vchannel", "vtrack"),
                              ("channel", "ctrack")):
            m = _re.search(prefix + r"=([A-Za-z0-9_]+)", options)
            if not m:
                continue
            name = m.group(1)
            t = _re.search(tname + r"=(-?\d+)", options)
            index = int(t.group(1)) if t else 0
            options = _re.sub(prefix + r"=[A-Za-z0-9_]+,?", "", options)
            options = _re.sub(tname + r"=-?\d+,?", "", options)
            coord = self.channelTrackCoord(name, index)
            if coord is None:
                continue
            ch = self.routingChannel(name)
            key = "bandy" if ch[2] else "trunkx"
            options = options.strip(",")
            options = (options + "," if options else "") + f"{key}{int(coord)}"
        return options.strip(",")

    def addChannelConnection(self, verticalLayer, horizontalLayer, regex,
                             channel, track, cuts=2, includeInstances="",
                             excludeInstances="", options=""):
        """Connect pins to a track of a named routing channel.

        The channel analog of addPowerConnection to a ring: the
        channel is registered by addRoutingChannel, the track is an
        index on it, and each call drops the selected pins onto that
        track. Successive calls for the SAME net on the same track
        extend one shared bar across the union of their spans, so a
        net can be attached group by group -- the pattern that
        otherwise takes two orthogonal routes whose bars only meet if
        their pin spans happen to overlap.
        """
        opts = f"hchannel={channel},htrack={track}"
        if options:
            opts += "," + options
        r = self.addOrthogonalConnectivityRoute(
            verticalLayer, horizontalLayer, regex, opts, cuts,
            excludeInstances, includeInstances)
        #- the shared bar: remember this call's span and pave the
        #- union, so the next call's bar lands on the same metal
        coord = self.channelTrackCoord(channel, track)
        if coord is None:
            return r
        rects = self.getNodeAccessRects(regex.strip("^$"), verticalLayer,
                                        includeInstances=includeInstances,
                                        excludeInstances=excludeInstances)
        if not rects:
            return r
        x1 = min(rr.x1 for rr in rects)
        x2 = max(rr.x2 for rr in rects)
        if not hasattr(self, "_channel_bars"):
            self._channel_bars = {}
        key = (channel, int(track), regex)
        if key in self._channel_bars:
            ox1, ox2 = self._channel_bars[key]
            x1, x2 = min(x1, ox1), max(x2, ox2)
        self._channel_bars[key] = (x1, x2)
        rules = Rules.getInstance()
        hw = rules.get(horizontalLayer, "width")
        bar = Rect(horizontalLayer, int(x1), int(coord - hw / 2),
                   int(x2 - x1), int(hw))
        bar.net = regex.strip("^$")
        self.add(bar)
        return r

    def addOrthogonalConnectivityRoute(self, verticalLayer, horizontalLayer, regex, options, cuts, excludeInstances, includeInstances, includeGroups=""):
        options = self._resolveChannelOptions(options)
        options = self._withCuts(options, cuts)
        self.log.info(
            f"addOrthogonalConnectivityRoute(verticalLayer={verticalLayer}, horizontalLayer={horizontalLayer}, regex={regex}, options={options}, cuts={cuts}, excludeInstances={excludeInstances}, includeInstances={includeInstances}, includeGroups={includeGroups})"
        )
        for node in list(self.nodeGraphList):
            if not re.search(regex, node):
                continue
            log = logging.getLogger("LayoutCell")
            log.info(f"addOrthogonalConnectivityRoute: node={node}")
            g = self.nodeGraph.get(node)
            if g is None:
                continue
            # Use whatever layer the port lives on; the route engine adds
            # the cuts up to verticalLayer/horizontalLayer.
            rects = self.getNodeAccessRects(node, verticalLayer, includeInstances=includeInstances, excludeInstances=excludeInstances, includeGroups=includeGroups, options=options)
            if len(rects) == 0:
                self.log.error(f"Could not find rectangles on {node} {regex} {len(rects)}")
                continue
            #- accessLayer=X: the pin already carries same-net metal on
            #- X (a subcell's own rail pad), so the route attaches
            #- there instead of stacking from the pin layer -- whose
            #- cut would partially overlap the subcell's own cut,
            #- which the via rules forbid.
            m = re.search(r"accessLayer=(\w+)", options or "")
            if m:
                rects = [r.getCopy(m.group(1)) for r in rects]
            try:
                from .route import OrthogonalLayerRoute
                r = OrthogonalLayerRoute(node, verticalLayer, horizontalLayer, rects, options, cuts=cuts)
                self._annotateRoute(r, "addOrthogonalConnectivityRoute", {
                    "verticalLayer": verticalLayer,
                    "horizontalLayer": horizontalLayer,
                    "regex": regex,
                    "options": options,
                    "cuts": cuts,
                    "excludeInstances": excludeInstances,
                    "includeInstances": includeInstances,
                    "includeGroups": includeGroups,
                    "node": node,
                })
                log.info(f"addOrthogonalConnectivityRoute: r={r}")
                self.add(r)
                r.route()
            except Exception as e:
                log.error(f"addOrthogonalConnectivityRoute: Exception={e}")
                for rr in rects:
                    self.add(rr.getCopy(verticalLayer))

    def addPortOnEdge(self,layer,node,location,routeType, options):
        self.log.info(f"addPortOnEdge(layer={layer}, node={node}, location={location}, routeType={routeType}, options={options})")
        if node not in self.ports:
            self.log.error(f"{node} not a port")
            return
        p = self.ports[node]
        if not getattr(p, "routeLayer", None) and getattr(p, "layer", ""):
            p.routeLayer = p.layer
        if not getattr(p, "pinLayer", None) and getattr(p, "routeLayer", ""):
            p.pinLayer = Port._resolve_pin_layer(p.routeLayer)
        r = p.get()
        if not r:
            self.log.error("no port rectangle")
            return
        rp = r.getCopy(layer)
        rules = Rules.getInstance()
        offset_tracks = 0
        if options:
            m = re.search(r"offset_track([+-]?\d+)", options)
            if m:
                offset_tracks = int(m.group(1))
        if(location == "bottom"):
            rp.moveTo(rp.x1,self.y1)
            if offset_tracks != 0 and rules is not None:
                rp.translate(offset_tracks * rules.get("ROUTE", "horizontalgrid"), 0)
        elif (location == "top"):
            rp.moveTo(rp.x1,self.y2-rp.height())
            if offset_tracks != 0 and rules is not None:
                rp.translate(offset_tracks * rules.get("ROUTE", "horizontalgrid"), 0)
        elif (location == "right"):
            rp.moveTo(self.x2 - r.width(),rp.y1)
            if offset_tracks != 0 and rules is not None:
                rp.translate(0, offset_tracks * rules.get("ROUTE", "verticalgrid"))
        elif (location == "left"):
            rp.moveTo(self.x1,rp.y1)
            if offset_tracks != 0 and rules is not None:
                rp.translate(0, offset_tracks * rules.get("ROUTE", "verticalgrid"))
        #- `narrowpin`: the edge pin is one wire of `layer` across, about
        #- the middle of where the port's copy stands. A port drawn wide
        #- for the cell's own hops (a 0.9 um li pin) otherwise comes out
        #- on the edge at that width, on the edge's layer, and a
        #- neighbouring pin's riser a lane away in the parent lands on it
        #- (REY_PLL_DIVN: CK_FB on M5 beside CKO0)
        if options and re.search(r"narrowpin", options) and rules is not None:
            w = int(rules.get(layer, "width"))
            if location in ("top", "bottom") and rp.width() > w:
                c = int(rp.centerX())
                rp.setLeft(c - w // 2)
                rp.setRight(c - w // 2 + w)
            elif location in ("left", "right") and rp.height() > w:
                c = int(rp.centerY())
                rp.setBottom(c - w // 2)
                rp.setTop(c - w // 2 + w)
        start = [p]
        stop = [rp]
        try:
            from .route import Route
            route = Route(node,layer,start,stop,options,routeType)
            self._annotateRoute(route, "addPortOnEdge", {
                "layer": layer,
                "node": node,
                "location": location,
                "routeType": routeType,
                "options": options,
            })
            route.route()
            self.add(rp)
            self.add(route)
            p.set(rp)
        except Exception as e:
            self.log.error(f"addPortOnEdge: Failed to create route for node '{node}': {e}. Adding rect directly.")
            self.add(rp)
            p.set(rp)

    def promoteInstancePort(self, node, instanceRegex, location, layer,
                            excludeInstances="", stopLayer="", offset=0,
                            jog=None):
        """Carry a SUBCELL's port out to this cell's edge, as a pin.

        `addPortOnEdge` does this for a net that is already one of this
        cell's ports. The net that needs it most is not: a powerdown
        signal lives deep inside a finished subcell, and the parent has
        to present it at an edge before anything above can reach it.
        That was hand-drawn geometry -- a Rect for the riser, a 1x1
        Cut, a pad sized by a literal, an attach point 2400 off the
        pin's left edge -- in the one design that needed it.

        Every number here comes from the technology instead:

        - the CUT is the largest that fits the pin (`_fittedCut`), so
          the rule against 1x1 vias holds here too;
        - the PAD on each intermediate layer is the minimum area that
          layer demands, because a bare cut pad is under it;
        - the ATTACH POINT is `space + width/2` in from the end of a
          WIDE pin. Mid-bar, the cut pad's overhang lands a fraction of
          a lane from the neighbouring track's bar (met3.2, measured);
          a pin no wider than a pad is its own only landing and is
          taken at its centre.

        The riser runs on `layer` from the pin to `location` ("top",
        "bottom", "left", "right"), and the rect at the edge becomes
        this cell's port for `node`.

        `stopLayer` is where the stack LANDS, when the SUBCELL ALREADY
        CARRIES THE PORT UP. One concept, one word: it is the same
        `stopLayer` as `Cut.getCutsForRects`'s and the same as a
        route's `endStopLayer<L>`. Its own route put a via on the pin
        and a pad above it; driving a second stack down to the pin
        layer then lands a second via beside the first, tens of
        nanometres off, and magic cannot represent two contacts of one
        type half over each other -- "This layer can't abut or
        partially overlap between subcells". Measured on
        LELOTEMP_BIAS_IBP: `VIA1` at 78.905,85.765 against
        LELOTEMP_OTAR_P_BIAS's at 78.945,85.805, with that subcell's
        M2 already over the pin.

        It is the same thought as `endStopLayer` on a route, which the
        one design that needs this already uses a few lines away: meet
        the pin on the metal it has been brought up to, and leave one
        via where there were two.
        """
        made = 0
        for inst in self.iterInstances():
            nm = getattr(inst, "instanceName", "") or ""
            if not re.search(instanceRegex, nm):
                continue
            if excludeInstances and re.search(excludeInstances, nm):
                continue
            pt = (getattr(inst, "instancePorts", None) or {}).get(node)
            r = pt.get() if pt is not None else None
            if r is None:
                continue
            if jog:
                r = self._promoteJog(node, r, *jog)
                if r is None:
                    continue
                self._promoteRect(node, r, location, layer, "", 0, True)
            else:
                self._promoteRect(node, r, location, layer, stopLayer,
                                  offset)
            made += 1
        if not made:
            self.log.warning(f"promoteInstancePort: no instance matching "
                             f"{instanceRegex} exposes {node}")
        return self

    def promoteRailPort(self, node, location, layer, stopLayer="",
                        offset=0, key=None, center=False):
        """promoteInstancePort for this cell's OWN channel bar: the net
        crosses the cell on `rail_<node>` (or `rail_<key>`) rather than
        living on one subcell's pin, and that bar is what the riser
        leaves from."""
        rr = (getattr(self, "named_rects", {}) or {}).get(
            f"rail_{key or node}")
        r = rr.getDefault() if rr is not None and hasattr(
            rr, "getDefault") else rr
        if r is None:
            self.log.error(f"promoteRailPort: no rail for {node}")
            return self
        self._promoteRect(node, r, location, layer, stopLayer, offset,
                          center)
        return self

    def _promoteJog(self, node, r, jlayer, x):
        """Out of the pin sideways before the riser: up to `jlayer` on
        the pin, along it to `x` at the pin's height. For a pin the
        straight riser cannot leave from -- an output under a standard
        cell's supply strip (REY_PLL_ROSC's CK, under the buffer's VSS
        M4) leaves on the layer below the strip to a free column. Returns
        the rect at `x` the riser then starts from.

        `jlayer` may be the pin's own layer: the pin then only grows a
        bar to `x`, with no cut. That is a pin whose straight riser
        would stand a fraction of a lane from a neighbour's (REY_PLL's
        CKO0 beside CK_FB at the divider's edge): it steps aside on the
        metal it is already on."""
        from .cut import Cut
        from .rect import Rect
        rules = Rules.getInstance()
        cx, cy = int(r.centerX()), int(r.centerY())
        ct = None
        if jlayer != r.layer:
            ct = (self._fittedCut(r, jlayer)
                  or Cut.getInstance(r.layer, jlayer, 1, 1))
            if ct is None:
                self.log.error(f"promote {node}: no cut {r.layer}-{jlayer}")
                return None
            ct.moveCenter(cx, cy)
            self.add(ct)
        if ct is not None and r.layer == self._pinLayer():
            ux1, uy1 = min(int(r.x1), int(ct.x1)), min(int(r.y1), int(ct.y1))
            ux2, uy2 = max(int(r.x2), int(ct.x2)), max(int(r.y2), int(ct.y2))
            cov = Rect(r.layer, ux1, uy1, ux2 - ux1, uy2 - uy1)
            cov.setNet(node)
            self.add(cov)
        wj = int(rules.get(jlayer, "width"))
        x = int(x)
        bar = Rect(jlayer, min(cx, x) - wj // 2, cy - wj // 2,
                   abs(x - cx) + wj, wj)
        bar.setNet(node)
        self.add(bar)
        end = Rect(jlayer, x - wj // 2, cy - wj // 2, wj, wj)
        end.setNet(node)
        return end

    def _promoteRect(self, node, r, location, layer, stopLayer="",
                     offset=0, center=False):
        """The riser, its stack and the edge pin for one rect `r` --
        see promoteInstancePort. `offset` (database units) moves the
        riser along the pin from where it would stand: the lane that
        clears the neighbours' risers is the caller's to choose."""
        from .cut import Cut
        from .rect import Rect
        rules = Rules.getInstance()
        w = int(rules.get(layer, "width"))
        #- in from the END of a wide pin, not its middle
        reach = int(rules.get(r.layer, "space")) + \
            int(rules.get(r.layer, "width")) // 2
        pad = self._minAreaPad(layer)
        if int(r.x2 - r.x1) > 2 * pad and not center:
            cx = int(r.x1) + reach
        else:
            cx = int(r.centerX())
        cy = int(r.centerY())
        if location in ("left", "right"):
            cy += int(offset)
        else:
            cx += int(offset)

        horizontal = location in ("left", "right")
        if location == "top":
            lo, hi = cy - w, int(self.y2)
        elif location == "bottom":
            lo, hi = int(self.y1), cy + w
        elif location == "right":
            lo, hi = cx - w, int(self.x2)
        else:
            lo, hi = int(self.x1), cx + w
        if horizontal:
            riser = Rect(layer, lo, cy - w, hi - lo, 2 * w)
        else:
            riser = Rect(layer, cx - w, lo, 2 * w, hi - lo)
        riser.setNet(node)
        self.add(riser)

        #- the bottom of the stack: the pin's own layer, unless the
        #- subcell has already brought the net up and said so
        base = stopLayer or r.layer
        if base != r.layer:
            rb = r.getCopy()
            rb.layer = base
            ct = (self._fittedCut(rb, layer)
                  or Cut.getInstance(base, layer, 1, 1)
                  or Cut.getInstance(layer, base, 1, 1))
        else:
            ct = (self._fittedCut(r, layer)
                  or Cut.getInstance(r.layer, layer, 1, 1)
                  or Cut.getInstance(layer, r.layer, 1, 1))
        if ct is not None:
            ct.moveCenter(cx, cy)
            self.add(ct)

        #- magic refuses a PARTIAL overlap of top-level geometry on
        #- a subcell's on the same layer, and covering the pin
        #- EXACTLY is not enough: a via that lands on a pin is
        #- wider than the pin (a 1x1 M1-M5 stack is 4800 against a
        #- 3200 tab), so its own enclosure is top-level metal
        #- hanging over the subcell's edge -- which is the partial
        #- overlap, one step out. The cover is the union of the pin
        #- and the via, so the subcell's shape is wholly inside it.
        #- ...and NOT when the stack starts above the pin: this cell
        #- then paints nothing on the pin's layer, so there is
        #- nothing of its own to make wholly cover the subcell's
        if ct is not None and base == r.layer and (
                r.layer == layer or r.layer == self._pinLayer()):
            ux1 = min(int(r.x1), int(ct.x1))
            uy1 = min(int(r.y1), int(ct.y1))
            ux2 = max(int(r.x2), int(ct.x2))
            uy2 = max(int(r.y2), int(ct.y2))
            cov = Rect(r.layer, ux1, uy1, ux2 - ux1, uy2 - uy1)
            cov.setNet(node)
            self.add(cov)
        #- the intermediate layers' own pads: a via stack leaves a
        #- cut-sized shape on each, and a cut-sized shape is under
        #- the minimum area every one of them asks for
        #- ONLY WHERE THE TECHNOLOGY STATES AN AREA: _minAreaPad falls
        #- back to the routing WIDTH as a half side, so without an area
        #- rule this drew a 0.6 um square of met1 on every pin's stack
        #- and it reached the next device's wiring (REY_PLL_CP: UP onto
        #- VBN, DN_N onto VBP). The cut's own pads are its enclosure,
        #- and Cut grows them to the area where there is one.
        for mid in self._layersBetween(base, layer):
            area = rules.getArea(mid)
            if not area:
                continue
            p = (int(math.ceil(math.sqrt(area))) + 1) // 2
            mp = Rect(mid, cx - p, cy - p, 2 * p, 2 * p)
            mp.setNet(node)
            self.add(mp)

        #- the EDGE is the pin the level above reaches
        if horizontal:
            px = int(self.x1) if location == "left" else int(self.x2) - 4 * w
            pin = Rect(layer, px, cy - w, 4 * w, 2 * w)
        else:
            py = int(self.y1) if location == "bottom" else int(self.y2) - 4 * w
            pin = Rect(layer, cx - w, py, 2 * w, 4 * w)
        pin.setNet(node)
        #- PART OF THE CELL, not only the port's: a port FOLLOWS its
        #- rect, and a rect nobody holds is not moved when the cell is
        #- translated after this. A net that was already a port (a
        #- channel bar's) kept its pad where it was drawn, 0.48 x 1.5 um
        #- off the riser, and the riser and the pin came apart
        #- (REY_PLL_CP's VCTRL and VBP). A NEW port is a child itself
        #- and moves on its own; holding its rect too moved it twice.
        if node in self.ports:
            self.add(pin)
        self.updatePort(node, pin)

    def _minAreaPad(self, layer):
        """Half the side of the smallest square meeting the layer's
        minimum area, falling back to its width when the technology
        states no area rule."""
        rules = Rules.getInstance()
        w = int(rules.get(layer, "width"))
        area = rules.getArea(layer)
        if not area:
            return w
        side = int(math.ceil(math.sqrt(area)))
        return max(w, (side + 1) // 2)

    def _layersBetween(self, a, b):
        """The metals strictly between `a` and `b` in the stack."""
        stack = self._metalStack()
        if a not in stack or b not in stack:
            return []
        i, j = sorted((stack.index(a), stack.index(b)))
        return stack[i + 1:j]

    def _runSelfMethod(self,name,args=()):
        if(hasattr(self,name)):
            self.log.info("Running " + name  + " with "+",".join(map(str,args)))
            getattr(self,name)(*args)
        else:
            self.log.warning(f"Could not find method {name} on {self.name}")


    def _runIfHas(self,module,method,args=()):
        if(hasattr(module,method)):
            fn = getattr(module,method)
            self.log.info("Running " + method + " from " + self.name + ".py")
            fn(self,*args)
            return True
        else:
            return False



    def _runMethod(self,module,moduleData,method,args=()):
        if(moduleData is not None):
            if(method in moduleData):
                data = moduleData[method]
                if(type(data) is list):
                    for d in data:
                        for k in d:
                            methodname = k
                            if(k.endswith("s")):
                                methodname = k[:-1]
                                for mdata in d[k]:
                                    self._runSelfMethod(methodname,mdata)
        self._runIfHas(module,method,*args)



    def hierarchy(self):
        """Build the cells this one is MADE OF, before it is placed.

        A flat cell is made of primitives and does nothing here. A cell
        that declares a decomposition splits its own netlist, builds a
        LayoutCell per part and registers each in the design ahead of
        itself -- so by the time place() runs, the instances it is
        about to place resolve to cells built moments ago in this same
        process. See SidecarCell.hierarchy.

        HERE, and not in readFromSpice: `dirname`, the place_* knobs
        and the default pycell are all set AFTER the read (cic.py), so
        a subcell built at read time inherits none of them and cannot
        find its own hooks. layout() is one line later and has
        everything.
        """
        return None

    @staticmethod
    def _cutOrigin(cell):
        """What to take off an instance's x1,y1 to place a Cut cell's
        rects WHERE THEY ARE DRAWN.

        A pad grown to the minimum area reaches below zero, and the
        magic printer does not correct for that: it draws the cell's
        rects at the instance's x1,y1 as they are. Correcting here and
        not there snapped a stack 30 nm off its twin in the subcell
        (LELOTEMP_BIAS_IBP, via2.1a).
        """
        return max(0, int(cell.x1)), max(0, int(cell.y1))

    def _cutRectsOf(self, obj, dx=0, dy=0, out=None, active=None):
        """Every cut-material rect under `obj`, in this cell's frame."""
        rules = Rules.getInstance()
        if out is None:
            out = []
        if active is None:
            active = set()
        if id(obj) in active:
            return out
        active.add(id(obj))
        for child in getattr(obj, "children", []) or []:
            if child is None:
                continue
            if hasattr(child, "isPort") and child.isPort():
                continue
            if hasattr(child, "isInstancePort") and child.isInstancePort():
                continue
            if child.isInstance():
                cell = (getattr(child, "layoutcell", None)
                        or getattr(child, "_cell_obj", None))
                if cell is None:
                    name = getattr(child, "cell", "")
                    design = getattr(self, "design", None)
                    if name and design is not None:
                        cell = design.cells.get(name)
                if cell is not None:
                    #- A CUT INSTANCE IS PLACED DIFFERENTLY. An ordinary
                    #- cell's geometry is relative to its origin, so the
                    #- shift is the instance's own x1; a Cut cell is
                    #- shared and cached with whatever origin it was
                    #- built at, and the shift is the difference. Using
                    #- x1 alone puts a subcell's vias somewhere else
                    #- entirely -- measured, the one at site D vanished
                    #- from this collection and its cut was never
                    #- offered the alignment.
                    ox, oy = 0, 0
                    if hasattr(child, "isCut") and child.isCut():
                        ox, oy = self._cutOrigin(cell)
                    self._cutRectsOf(cell, dx + child.x1 - ox,
                                     dy + child.y1 - oy, out, active)
                continue
            if child.isCell():
                self._cutRectsOf(child, dx, dy, out, active)
                continue
            if child.isRect():
                try:
                    material = rules.getLayer(child.layer).material
                except Exception:
                    continue
                if material == Layer.cut:
                    out.append((child.layer,
                                int(child.x1 + dx), int(child.y1 + dy),
                                int(child.x2 + dx), int(child.y2 + dy)))
        active.remove(id(obj))
        return out

    def _ownCuts(self, obj=None, dx=0, dy=0, out=None, active=None):
        """This cell's own cut INSTANCES, with their rects placed.

        Its own, meaning not inside a subcell: a cut dropped by a route
        of this cell, wherever the route sits in the child tree.
        """
        if out is None:
            out = []
        if active is None:
            active = set()
        if obj is None:
            obj = self
        if id(obj) in active:
            return out
        active.add(id(obj))
        for child in getattr(obj, "children", []) or []:
            if child is None:
                continue
            if hasattr(child, "isCut") and child.isCut():
                #- an InstanceCut has no children of its own: the
                #- geometry is in the Cut CELL it references, in that
                #- cell's frame, so the shift is instance origin minus
                #- cell origin and not the instance origin alone
                cell = (getattr(child, "_cell_obj", None)
                        or getattr(child, "layoutcell", None))
                if cell is None:
                    out.append((child, self._cutRectsOf(child)))
                    continue
                ox, oy = self._cutOrigin(cell)
                out.append((child,
                            self._cutRectsOf(cell, int(child.x1) - ox,
                                             int(child.y1) - oy)))
                continue
            if child.isInstance():
                continue
            if child.isCell():
                self._ownCuts(child, dx, dy, out, active)
        active.remove(id(obj))
        return out

    def _alignCutsToSubcellCuts(self):
        """Snap a cut onto the identical cut a subcell already has there.

        Magic cannot represent two contacts of the same type that
        PARTIALLY overlap across a cell boundary -- a contact is one
        tile spanning both metals, and two tiles half on top of each
        other have no legal form. It says so as

            "This layer can't abut or partially overlap between subcells"

        and it is the whole of LELOTEMP_BIAS_IBP's 8 errors.

        The overlap is not a mistake in placement, it is the parent and
        the child both contacting the same port and each centring on its
        own copy of it: measured, a VIA3 the parent put at 61.280,70.060
        against the one LELOTEMP_OTAR had at 61.370,70.080, and a VIA1
        0.04 um off its twin in LELOTEMP_OTAR_P_BIAS. Tens of
        nanometres, from rounding, twice in a 7842 cut cell.

        WHAT DOES *NOT* MATTER, measured before this was written:
        contacts of DIFFERENT types overlapping across cells. A router
        via over a device's own CO happens ~100 times in each of
        LELOTEMP_CMP, LELOTEMP_CCMP and LELOTEMP_OTAR and all three are
        0 DRC. Only same-layer partial overlaps track the errors: 0, 0,
        0 against 2 in BIAS_IBP. A pass that chased every overlap would
        move a hundred innocent vias per cell.

        So: same layer, same size, partially overlapping, and the shift
        no larger than the cut itself. Anything else is left alone and
        logged -- a cut that would have to move further is not the same
        contact seen twice, and moving it would be a guess.
        """
        #- BELOW is the SUBCELLS' cuts only. Collecting every cut in the
        #- cell would compare this cell's own cuts against each other,
        #- and two cuts of one cell partially overlapping is not this
        #- rule -- magic resolves those into one tile without complaint.
        below = []
        for child in self.children:
            if child is None or not child.isInstance():
                continue
            if hasattr(child, "isCut") and child.isCut():
                continue
            cell = (getattr(child, "layoutcell", None)
                    or getattr(child, "_cell_obj", None))
            if cell is None:
                name = getattr(child, "cell", "")
                design = getattr(self, "design", None)
                if name and design is not None:
                    cell = design.cells.get(name)
            if cell is not None:
                self._cutRectsOf(cell, int(child.x1), int(child.y1), below)
        own = self._ownCuts()
        if not below or not own:
            return
        byLayer = {}
        for layer, x1, y1, x2, y2 in below:
            byLayer.setdefault(layer, []).append((x1, y1, x2, y2))
        moved = 0
        for cut, rects in own:
            delta = None
            for layer, ax1, ay1, ax2, ay2 in rects:
                for bx1, by1, bx2, by2 in byLayer.get(layer, ()):
                    ox1, oy1 = max(ax1, bx1), max(ay1, by1)
                    ox2, oy2 = min(ax2, bx2), min(ay2, by2)
                    if ox1 >= ox2 or oy1 >= oy2:
                        continue
                    #- identical, or one wholly inside the other: legal
                    if ((ox1, oy1, ox2, oy2) == (ax1, ay1, ax2, ay2)
                            or (ox1, oy1, ox2, oy2) == (bx1, by1, bx2, by2)):
                        continue
                    w, h = ax2 - ax1, ay2 - ay1
                    if (bx2 - bx1, by2 - by1) != (w, h):
                        self.log.warning(
                            f"{self.name}: {layer} cut at {ax1},{ay1} "
                            f"partially overlaps a DIFFERENT SIZED cut at "
                            f"{bx1},{by1}; left alone, magic will report it")
                        continue
                    dx, dy = bx1 - ax1, by1 - ay1
                    if abs(dx) > w or abs(dy) > h:
                        self.log.warning(
                            f"{self.name}: {layer} cut at {ax1},{ay1} "
                            f"partially overlaps one at {bx1},{by1}, too far "
                            f"to be the same contact; left alone")
                        continue
                    delta = (dx, dy)
                    break
                if delta:
                    break
            if delta:
                where = rects[0] if rects else None
                cut.translate(delta[0], delta[1])
                moved += 1
                #- WHERE, not just how far. "cut moved 200,400" is true of
                #- any cut in the cell and cannot be checked against the
                #- geometry afterwards; the site and the layer can.
                self.log.info(
                    f"{self.name}: {getattr(cut, 'cell', '?')} moved "
                    f"{delta[0]},{delta[1]} "
                    f"({where[0] if where else '?'} at "
                    f"{where[1] if where else '?'},"
                    f"{where[2] if where else '?'}) onto the identical cut "
                    f"a subcell already has there")
        if moved:
            self.updateBoundingRect()

    def layout(self,pycell=None,data=None):
        self.ignoreBoundaryRouting = False
        self.log.info(f"Assembling layout....")

        self.hierarchy()

        self._runMethod(pycell,data,"beforePlace")
        #- Place cell
        self.log.info(f"place()")
        self.place()

        self._runMethod(pycell,data,"afterPlace")

        # Route internal (dummy) routes immediately so later routes can use their geometry
        for r in list(self.routes):
            if getattr(r, 'debug_internal', False):
                r.route()
                r._pre_routed = True

        #- STACKS ROUTE THEMSELVES FIRST, and the system asks them --
        #- the design should not have to wire this up in its own
        #- beforeRoute. Innermost first is the whole point of the
        #- hierarchy: a stack's internal nets are settled against a
        #- handful of instances before the parent commits a single
        #- track to crossing the cell.
        #-
        #- HERE, and not in afterPaint where it used to sit. A pycell
        #- called after paint can add all the Routes it likes; route()
        #- has already run and nothing will ever draw them. That is what
        #- made the first stack pycell look like it worked -- it logged
        #- a success and left every net it touched open.
        self._runStackPycells()

        self._runMethod(pycell,data,"beforeRoute")

        self.log.info(f"route()")
        self.route()

        self._runMethod(pycell,data,"afterRoute")

        #- reconciling contacts with the cells below is an ASSEMBLY's
        #- business and happens there (HierPycell.routeHier). It sat
        #- in this pipeline, where it ran for every cell ever built
        #- and had work to do only in the few that place other cells.

        self._runMethod(pycell,data,"beforePaint")

        self.log.info(f"paint()")

        self._runMethod(pycell,data,"afterPaint")


        self._runMethod(pycell,data,"beforePorts")
        self.log.info(f"addAllPorts()")
        self.addAllPorts()
        self._runMethod(pycell,data,"afterPorts")
