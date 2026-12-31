"""The declarative sidecar: <CELL>.py IS the cell.

One class per cell, subclassing SidecarCell; one nested class per
subcell, subclassing the REAL placement groups (Stack is a
StackGroup), so a hook's `self` is the group that was actually built
-- group-scoped routing, live pins, the same object the recipe
placed. The floorplan, supplies and the assembled top are class
declarations on the cell itself, because the assembled top IS the
cell:

    from cicpy.sidecar import SidecarCell, Stack, Mirror

    class LELOTEMP_OTAR(SidecarCell):

        place = {"groupbreak": 6, "channel": 6}   # flat-build knobs

        class p_bias(Stack):
            match = r'^(xba\\d+|xstack_p_bias_(top|bot))$'
            group = "pmos"
            channel = "bias"                # named vertical channel
            order = ['xba1', 'xba8', 'xba2']

            def beforeRoute(self, entry):   # self IS the built group
                self.addConnectivityRoute(...)      # group-scoped
                self.layout.addConnectivityRoute(...)  # parent-scoped
                return None                 # True = fully routed here

        class n_mirr(Mirror):
            match = r'...'

        rows = [[n_load_a, n_load_b], [p_in_a, p_bias]]  # the classes
        supplies = [{"net": "VDD_1V8", "ring": "t", "strap": "top"}]

        channel = 13 * PITCH   # between the rows in the top
        routes = [             # the top's ChannelRoutes: how the
            {"net": "VCP", "track": 6,           # pieces are JOINED.
             "drops": [[n_mirr, "M2", "left"]]},   # May be empty; the
        ]                                   # subcell classes above are
                                            # what make the cell assembled

The class name is the subcell name. `rows` and drop entries
reference the classes themselves, so a typo is a NameError at import
time, not an empty match at publish time.

Hooks are real methods -- (self, entry), where entry is the
subcell's plan (instances, ports, internal, type) -- and the
contract is checked by inheritance: the API they call is the group's
own, so a rename in cellgroup.py breaks the design file loudly.
beforePlace adjusts the stack before anything routes; beforeRoute
routes the subcell's internal nets and returns True to claim the
subcell as ROUTED (the built-in router leaves it alone), None to let
the built-in router take what it will. There is no class-level
`route` hook: LayoutCell.route() is a real method a class hook would
shadow. The file-based <SUBCELLNAME>.py escape hatch keeps the old
no-self contract, legacy `route` included.

The class IS the LayoutCell. SidecarCell subclasses both recipes in
core/sidecarcell.py -- SidecarPycell, which places devices, and
HierPycell, which builds a cell per subcell and assembles them -- so
a cell that needs more than declarations overrides beforePlace /
afterPlace / beforeRoute / place / route and calls super(); the
escape hatch is ordinary inheritance. There is ONE object per build:
the cell the framework builds is the instance of the design's own
class, and it is handed to itself as the pycell, so every hook the
design declares runs.

Which recipe a cell gets is a property of what it HOLDS, not of how
it was constructed: declare subcell classes and the cell is made of
subcells -- hierarchy() splits its netlist, builds each part as a
cell and registers it, and place() tiles them -- declare none and it
is made of devices. `routes` says how the pieces are JOINED, not
whether they exist: a cell with subcells and `routes = []` is still
assembled, it simply has no channel routes to declare. One pass, one
process, one object; there is no <CELL>_HIER scaffold, no generated
netlist between two passes, and no role to pass to a constructor.

`compile()` turns the class into the spec dict the recipes consume;
detection in cic.py is by content: a module defining a SidecarCell
subclass is a sidecar. A module with module-level hooks and `data`, the
old kind, is refused unless --classic is given (check_classic).
"""
import itertools
import logging
import re
import os
import sys

from cicpy.core.cellgroup import StackGroup
from cicpy.core.layoutcell import LayoutCell
from cicpy.core.sidecarcell import SidecarPycell, HierPycell

log = logging.getLogger("Sidecar")

_counter = itertools.count()

#- the declarative keys a subcell class may carry. Only keys the
#- class actually states reach the spec: presence matters downstream
#- (the assembly registers a channel only for a subcell that names
#- one).
#-
#- `paths`/`mazes`/`paths_only`/`blocked` are the DECLARED form of the
#- same decision `wires` records. A wires block is the search's
#- conclusion in resolved terms, guarded by a placement fingerprint; a
#- path names pins and lanes, so it is recomputed every run and a
#- resize moves it instead of invalidating it. `blocked` is the one
#- part of a wires block that carried no geometry to begin with -- this
#- net is not for the maze router to draw -- and it keeps working the
#- same way, without a key, because there is nothing in it to go stale.
_SUBCELL_KEYS = ("match", "cell", "group", "channel", "order", "fill", "xspace",
                 "ongrid",
                 "wires", "wires_key",
                 "paths", "mazes", "paths_only", "blocked")
def _user_bases(cls):
    """The design-authored classes of cls's MRO, base first.

    Everything defined under cicpy is framework; everything else is
    the design's, including an intermediate base a design writes for
    shared defaults.
    """
    return [b for b in reversed(cls.__mro__)
            if not (b.__module__ or "").startswith("cicpy.")
            and b is not object]


def _attrs(cls, keys):
    out = {}
    for base in _user_bases(cls):
        for k in keys:
            if k in vars(base):
                v = vars(base)[k]
                #- a list that takes some lines to make, `paths` mostly,
                #- can be a property. It is asked of the class: there is
                #- no placed stack yet
                out[k] = v.fget(cls) if isinstance(v, property) else v
    return out


class Stack(StackGroup):
    """A declared subcell. It IS the StackGroup the recipe builds.

    The hooks a design overrides (beforePlace, afterPlace, beforeRoute
    ... afterPorts) are no-ops on CellGroup, so a declared stack and one
    made with addStack() answer to the same calls.
    """
    type = "stack"

    def __init__(self, layout, name=None):
        super().__init__(layout, name or type(self).__name__)
        self.kind = self.type

    #- declaration order is spec order: membership regexes are tried
    #- first to last, so the file reads specific to general
    _sidecar_index = 0

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        cls._sidecar_index = next(_counter)


class Block(Stack):
    """A subcell with a sidecar of its own.

    `cell` is its name, and <cell>.py beside the parent's file its
    sidecar. `groups` names the groups of instances it is made of: the
    group of `xdiva3` is `xdiva`.
    """
    type = "block"
    cell = ""
    groups = ()


def _all(patterns):
    return "^(" + "|".join(f"(?:{p})" for p in patterns) + ")$"


def _fills(name):
    "The fill transistors of a column, as the schematic names them."
    return rf"xfill_{name}(?:_\d+|<\d+>)"


def _listed(x):
    return [x] if isinstance(x, str) else list(x)


class _Matched(Stack):
    """What a column of matched transistors has in common. The layout takes
    the transistors as the schematic gives them: how many and how large is
    not its business."""

    def _matching(self, patterns):
        "Instances whose name one of the patterns is, from the bottom up."
        rx = re.compile(_all(_listed(patterns)))
        return sorted((i for i in self.instances if rx.match(i.instanceName)),
                      key=lambda i: i.y1)

    @staticmethod
    def _pin(inst, terminal):
        for q in inst.children:
            if q.isPort() and q.childName == terminal:
                return q
        raise ValueError(f"{inst.instanceName} has no terminal {terminal}")

    def _net(self, devices, terminal):
        nets = {self._pin(i, terminal).name for i in devices}
        if len(nets) != 1:
            raise ValueError(f"{type(self).__name__}: {terminal} of the "
                             f"matched transistors is on {sorted(nets)}")
        return nets.pop()

    def _alike(self, devices):
        cells = {i.cell[:-1] if i.cell.endswith("D") else i.cell
                 for i in devices}
        if len(cells) != 1:
            log.error(f"{type(self).__name__}: not the same transistor: "
                      f"{sorted(cells)}")
        ys = [int(i.y1) for i in devices]
        if any(b - a != devices[0].height() for a, b in zip(ys, ys[1:])):
            log.error(f"{type(self).__name__}: something stands between the "
                      f"matched transistors")

    def _rail(self, net, terminal, lane):
        """A wire up the column on the layer of the pins, over the transistors
        that have `terminal` on the net. Declared like any path: it is drawn
        with them, and the search leaves the net alone."""
        names = [i.instanceName for i in self.instances
                 if any(q.isPort() and q.childName == terminal
                        and q.name == net for q in i.children)
                 and i.instanceName != getattr(self, "off", None)]
        if len(names) > 1:
            self._declare(dict(net=net, layer="M1", steps=[("trunk", lane)],
                               pins=_all(re.escape(n) for n in names)))

    def _tie(self, top, gate):
        """The transistor that is always off, which stands on `top`: its drain
        down to the gate of that, past its source, and its own gate up to its
        other source."""
        from cicpy.core.path import PITCH, pin
        from cicpy.core.sidecarcell import length
        off = self._matching(self.off)[0]
        d, s, g = (self._pin(off, t).get().getCopy() for t in "DSG")
        step = (d.centerY() - s.centerY()) / length(1 * PITCH, self.layout)
        name = top.instanceName
        self._declare(dict(
            net=gate, layer="M1", start=(self.off, gate), stop=(name, gate),
            steps=[("movex", pin(self.off, gate, "x2") - 0.25 * PITCH),
                   ("movey", pin(self.off, gate, "y") - step * PITCH),
                   ("movex", pin(name, gate, "x")),
                   ("movey", pin(name, gate, "y")), ("end",)]))
        p = self.layout.path(self._pin(off, "G").name, "M1", start=[g],
                             stop=[g])
        p.start()
        p.movey(pin(self.off, gate, "y") + step * PITCH)
        p.movex(pin(self.off, gate, "x"))

    def _declare(self, path):
        e = self.layout.spec["stacks"][0]
        e["paths"] = list(e.get("paths") or []) + [path]

    def _meet(self, net, inst, terminal):
        self.layout.updatePort(net, self._pin(inst, terminal).get().getCopy(),
                               routeLayer="M1")


class _Half(_Matched):
    "One side of a DiffPair, a column."
    type = "diffpair"
    fill = True
    units, off = "", None

    def beforeRoute(self, entry):
        from cicpy.core.path import left_of_pins, right_of_pins, tab_lane
        units = self._matching(self.units)
        self._alike(units)
        gate, drain, source = (self._net(units, t) for t in "GDS")
        self._rail(drain, "D", right_of_pins())
        self._rail(gate, "G", tab_lane())
        self._rail(source, "S", left_of_pins())
        if not self.off:
            log.warning(f"{self.layout.name}: the gate {gate} has no drain "
                        f"on M1, name a transistor in `off`")
            return
        self._tie(units[-1], gate)

    def afterPorts(self, entry):
        units = self._matching(self.units)
        mid = units[(len(units) - 1) // 2]
        for t, i in (("G", units[-1]), ("D", mid), ("S", mid)):
            self._meet(self._net(units, t), i, t)


class DiffPair(Stack):
    """A differential pair: two columns beside each other, `b` the mirror image
    of `a`, wires included.

        class pair(DiffPair):
            a, b = r"xp_in_a<\\d>", r"xp_in_b<\\d>"
            off = "xp_tie1", "xp_tie2"
            below = [("xp_in_c1", "xp_in_c2")]
            above = [("xp_out1", "xp_out2")]

    `off` is a transistor for each side that is always off. It gives the gate a
    drain on M1. `below` and `above` are what else stands in the columns, two
    and two. Fill transistors, `xfill_<name>_a_<n>`, go at the bottom.
    `rows` takes the class, and the columns are `x<name>_a` and
    `x<name>_b`. The drains, the gates and the common source are wired, what
    the pair is for is up to the cell.

    With `match` in place of `a` and `b` it is one column that the cell wires
    itself.
    """
    type = "diffpair"
    a = b = ""
    off = ()
    below = above = ()
    halves = ()

    def routeInternal(self):
        return (f"one column with a pair has no router; name `a` and `b`, or "
                f"ship a beforeRoute hook on {type(self).__name__}")

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if not cls.a:
            return
        halves = []
        for k, side in enumerate("ab"):
            units = getattr(cls, side)
            off = cls.off[k] if cls.off else None
            order = [_fills(f"{cls.__name__}_{side}")] \
                + [p[k] for p in cls.below] + _listed(units) \
                + ([off] if off else []) + [p[k] for p in cls.above]
            halves.append(type(f"{cls.__name__}_{side}", (_Half,), dict(
                __module__=cls.__module__, match=_all(order), order=order,
                group=vars(cls).get("group", "main"), units=units, off=off)))
        cls.halves = tuple(halves)

    @classmethod
    def _names(cls):
        return ["x" + h.__name__ for h in cls.halves]

    @classmethod
    def turn(cls, layout):
        "b turned over, where it stands."
        b = layout.getInstanceFromInstanceName(cls._names()[1])
        x, y = int(b.x1), int(b.y1)
        b.setAngle("MY")
        b.moveTo(x, y)
        b.updateBoundingRect()

    @classmethod
    def across(cls, layout):
        "The common source, straight across."
        from cicpy.core.path import pin
        a, b = (layout.getInstanceFromInstanceName(n) for n in cls._names())
        half = layout.parent.getLayoutCell(a.cell)
        rx = re.compile(_all(_listed(cls.a)))
        unit = next(i for i in half.iterInstances() if rx.match(i.instanceName))
        net = _Matched._pin(unit, "S").name
        return dict(net=net, start=(a.instanceName, net),
                    stop=(b.instanceName, net), options="2cuts,1vcuts",
                    steps=[("up", "M3"), ("movex", pin(b.instanceName, net,
                                                       "x")),
                           ("down", "M1"), ("end",)])

    @classmethod
    def check(cls, layout):
        """{layer: area without a mirror image} of the metal over the pair, the
        wires of the cell included."""
        a, b = (layout.getInstanceFromInstanceName(n) for n in cls._names())
        half = layout.parent.getLayoutCell(a.cell)
        kinds = []
        for inst, names in ((a, cls.a), (b, cls.b)):
            rx = re.compile(_all(_listed(names)))
            kinds.append(sorted(
                i.cell for i in layout.parent.getLayoutCell(
                    inst.cell).iterInstances() if rx.match(i.instanceName)))
        if kinds[0] != kinds[1]:
            log.error(f"{layout.name}.{cls.__name__}: a is {kinds[0]}, and b "
                      f"is {kinds[1]}")
        y1, y2 = int(a.y1), int(a.y2)
        #- b begins in the middle of the guard ring they share
        twice, wide = 2 * int(b.x1), int(half.x2 - half.x1)
        x1, x2 = twice // 2 - wide, twice // 2 + wide
        out = {}
        for r in layout.flatMetal():
            q = (max(int(r.x1), x1), max(int(r.y1), y1),
                 min(int(r.x2), x2), min(int(r.y2), y2))
            if q[0] < q[2] and q[1] < q[3]:
                out.setdefault(r.layer, []).append(q)
        return {k: _unmirrored(v, twice) for k, v in sorted(out.items())}


def _unmirrored(rects, twice):
    "Area of `rects` that has no mirror image about x = twice / 2."
    turned = [(twice - r[2], r[1], twice - r[0], r[3]) for r in rects]
    ys = sorted({y for r in rects for y in (r[1], r[3])})

    def spans(rs, y):
        out = []
        for lo, hi in sorted((r[0], r[2]) for r in rs if r[1] <= y < r[3]):
            if out and lo <= out[-1][1]:
                out[-1][1] = max(out[-1][1], hi)
            else:
                out.append([lo, hi])
        return out

    area = 0
    for y, up in zip(ys, ys[1:]):
        #- the ends of both, in order: between them one or the other is there
        ends = sorted([x for s in spans(rects, y) for x in s]
                      + [x for s in spans(turned, y) for x in s])
        area += (up - y) * sum(b - a for a, b in zip(ends[::2], ends[1::2]))
    return area


class Mirror(_Matched):
    """A current mirror in one column: the diodes, and the outputs above them.

        class mir(Mirror):
            diode, out = r"xn_mir<\\d>", "xn_out1"
            below = ["xn_off1"]

    The diode cells tie the gate to a drain on M1. A mirror without a diode,
    with the gate from an amplifier, has `off` instead: a transistor that is
    always off, as in a DiffPair. `below` and `above` are what else stands in
    the column.
    """
    type = "mirror"
    diode, out, off = (), (), None
    below = above = ()

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if (cls.diode or cls.out) and "match" not in vars(cls):
            cls.order = [_fills(cls.__name__), *_listed(cls.below),
                         *_listed(cls.diode), *_listed(cls.out),
                         *_listed(cls.off or ()), *_listed(cls.above)]
            cls.match = _all(cls.order)

    def routeInternal(self):
        if self.diode or self.out:
            return None
        return (f"name `diode` and `out`, or ship a beforeRoute hook on "
                f"{type(self).__name__}")

    def _transistors(self):
        return self._matching([*_listed(self.diode), *_listed(self.out)])

    def beforeRoute(self, entry):
        from cicpy.core.path import left_of_pins, right_of_pins, tab_lane
        from cicpy.core.mazerouter import supply_nets
        if not (self.diode or self.out):
            return
        devices = self._transistors()
        self._alike(devices)
        gate, source = self._net(devices, "G"), self._net(devices, "S")
        for i in self._matching(self.diode) if self.diode else ():
            if self._pin(i, "D").name != gate:
                log.error(f"{type(self).__name__}: {i.instanceName} is not "
                          f"a diode")
        if gate in supply_nets(self.layout):
            return
        self._rail(gate, "D", right_of_pins())
        self._rail(gate, "G", tab_lane())
        if source not in supply_nets(self.layout):
            self._rail(source, "S", left_of_pins())
        if self.off:
            self._tie(devices[-1], gate)
        elif not self.diode:
            log.warning(f"{self.layout.name}: the gate {gate} has no drain "
                        f"on M1, name a transistor in `off`")

    def afterPorts(self, entry):
        if self.diode or self.out:
            d = self._transistors()
            self._meet(self._net(d, "G"), d[0], "G")


class SidecarCell(SidecarPycell, HierPycell, LayoutCell):
    """Base of a declared cell -- and the cell. Subclass, declare, done.

    Class declarations: `place` (placement knobs), nested Stack
    classes, `rows` (the floorplan, bottom row first, referencing the
    classes), `supplies`, and for a cell made of subcells `channel`
    (between the rows, `10 * PITCH`) and `routes` (one ChannelRoute per crossing
    net).

    WHAT A CELL IS MADE OF is what it HOLDS. Nested Stack classes
    and the cell is made of SUBCELLS: hierarchy() splits its netlist,
    builds each part as a cell of its own and registers it, place()
    tiles them and route() lays the crossing nets. None, and the cell
    is made of DEVICES: the flat recipe places, fills, taps and routes
    them. `routes` decides neither -- it says how the pieces are
    JOINED. Either way it is one object, one pass, one process.

    An instance IS the LayoutCell the framework builds, and its own
    pycell -- so beforePlace, afterPlace, beforeRoute, afterPorts and
    the rest are the cell's own methods. The hook-shaped half of the
    flat recipe belongs to a cell made of devices; a design's own
    overrides belong to the cell whatever it is made of.
    """
    rows = []
    supplies = []
    #- instances of the schematic to open, so that what is inside them can
    #- be placed anywhere in this cell
    dissolve = ()
    #- between the rows, `10 * PITCH`; None is a number of the
    #- technology's routing tracks, see sidecarcell.default_channel
    channel = None
    routes = None
    #- `place` the declaration and place() the method are the same
    #- name on the same object now, so the declaration is read off
    #- the class ONCE, here, and taken off it -- see _place
    _place = {}

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        knobs = vars(cls).get("place")
        if isinstance(knobs, dict):
            cls._place = knobs
            delattr(cls, "place")

    def __init__(self, spec=None):
        LayoutCell.__init__(self)
        #- from the CLASS, which is the usual way, or from a spec --
        #- which is how a piece of a parent is built. Same object,
        #- same recipe; only where the declaration came from differs.
        self.spec = type(self).compile() if spec is None else spec
        self.noPowerRoute = True
        #- the flat recipe's data-driven half. resetOrigins is about
        #- placed devices; a cell that has none simply has nothing to
        #- reset, so this is not a switch either.
        self.data = SidecarPycell.recipe_data()

    #- WHAT A CELL IS MADE OF IS NOT A FLAG. It used to be
    #- `made_of_subcells`, read off whether `routes` was declared, and
    #- every step of the interface was guarded by it -- so overriding
    #- beforeRoute and calling super() ran the flat recipe or nothing
    #- at all depending on a declaration elsewhere in the class. What
    #- decides is CONTENT: a cell holds child cells, or it holds
    #- stacks of devices, and the two are mutually exclusive because
    #- a declared piece is always built as a cell.

    @property
    def subcells(self):
        """The pieces this cell is assembled from."""
        return self.spec.get("subcells", []) or []

    @property
    def stacks(self):
        """The device columns this cell places itself."""
        return self.spec.get("stacks", []) or []

    @classmethod
    def _pairs(cls):
        return [v for base in _user_bases(cls) for v in vars(base).values()
                if isinstance(v, type) and getattr(v, "halves", ())]

    def pathEntries(self):
        out = super().pathEntries()
        if self.subcells:
            out += [(p.across(self), None) for p in self._pairs()]
        return out

    def afterPorts(self, layout):
        super().afterPorts(layout)
        for p in self._pairs() if self.subcells else ():
            um2 = self.um ** 2
            bad = {k: v / um2 for k, v in p.check(self).items() if v}
            log.log(logging.WARNING if bad else logging.INFO,
                    f"{self.name}.{p.__name__}: "
                    + ("the metal is a mirror image" if not bad else
                       "metal without a mirror image, um2: " + ", ".join(
                           f"{k} {v:.3f}" for k, v in bad.items())))

    def drawTraces(self, traces, origin=(0, 0)):
        """Wires between finished blocks, for a floorplan that is worked out
        beforehand. Call it from beforeRoute.

        A trace is (net, layer, x, y, options, steps): where it starts, on
        which layer, its cut options, and then ("x", x), ("y", y) or a layer to
        change to. The distances are in um from `origin`, the corner of a block
        in database units, so the wires move with the block.
        """
        import math
        from cicpy.core.path import PITCH, pin
        from cicpy.core.rect import Rect
        from cicpy.core.sidecarcell import length
        um, pitch = self.um, length(1 * PITCH, self)
        #- a step takes an anchor and a number of pitches. The anchor is the
        #- smallest port there is, as a supply can have many rectangles
        size = lambda r: r.width() * r.height()
        inst, net = min(
            ((i, n) for i in self.iterInstances() for n in i.instancePorts),
            key=lambda t: (size(t[0].instancePorts[t[1]].get()),
                           t[0].instanceName, t[1]))
        port = inst.instancePorts[net].get()
        at = {"x": port.centerX(), "y": port.centerY()}

        def to(axis, v):
            d = (origin[axis == "y"] + v * um - at[axis]) / pitch
            #- a hair past the grid point, since it is cut to a whole number
            return pin(inst.instanceName, net, axis) \
                + (d + math.copysign(1e-7, d)) * PITCH

        layers = [f"M{k}" for k in range(1, 10)]
        for net_, layer, x, y, options, steps in traces:
            half = int(um) // 10
            r = Rect(layer, round(origin[0] + x * um) - half,
                     round(origin[1] + y * um) - half, 2 * half, 2 * half)
            r.setNet(net_)
            p = self.path(net_, layer, start=[r], stop=[r], options=options)
            p.start()
            for st in steps:
                if isinstance(st, str):
                    (p.up if layers.index(st) > layers.index(layer)
                     else p.down)(st)
                    layer = st
                else:
                    (p.movex if st[0] == "x" else p.movey)(to(*st))

    # -- the cell's own methods; what it HOLDS picks the recipe

    def place(self):
        if self.subcells:
            HierPycell.placeHier(self)
            for p in self._pairs():
                p.turn(self)
        else:
            #- to share a row, two cells must have the same nets there
            self.parent.with_nets = self.overlapCells
            try:
                if self._place.get("flip"):
                    self._orient(self._place["flip"])
                LayoutCell.place(self)
            finally:
                self.parent.with_nets = False

    def getPlaceOrder(self):
        """By group, and in a group by number: x2 before x10."""
        return sorted(self.ckt.instances, key=lambda i: (
            i.groupName, self._naturalInstanceNameKey(i.name)))

    def _orient(self, cells):
        """Stand cells on their head where that lets more neighbours share
        a row: those whose cell name matches the regex `cells`. Only in
        the columns that are not mirrored."""
        import itertools as it
        groups = [list(g) for _, g in it.groupby(self.getPlaceOrder(),
                                                 key=lambda i: i.groupName)]
        turns = lambda i: ("", "MX") if re.search(cells, i.subcktName) else ("",)
        for col in groups[::2] if self.alternateGroup else groups:
            best = {t: (0, [t]) for t in turns(col[0])}
            for a, b in zip(col, col[1:]):
                new = {}
                for turn in turns(b):
                    new[turn] = max(
                        ((n + self._couldShare(a, was, b, turn), way + [turn])
                         for was, (n, way) in best.items()),
                        key=lambda t: (t[0], -t[1].count("MX")))
                best = new
            way = max(best.values(), key=lambda t: (t[0], -t[1].count("MX")))[1]
            self.placeAngles.update(
                {i.name: a for i, a in zip(col, way) if a})

    def _couldShare(self, a, angle_a, b, angle_b):
        trial = LayoutCell()
        trial.name, trial.parent = self.name, self.parent
        below = trial.addInstance(a, 0, 0)
        below.setAngle(angle_a)
        inst = trial.addInstance(b, 0, int(below.y2))
        inst.setAngle(angle_b)
        y = inst.y1
        trial._shareRow(below, inst)
        return inst.y1 < y

    def route(self):
        if self.subcells:
            HierPycell.routeHier(self)
        else:
            LayoutCell.route(self)

    #- and no wrappers for beforePlace / afterPlace / beforeRoute:
    #- they are inherited. They existed to hold the `if not
    #- made_of_subcells` guards, and forwarding to the class you
    #- already inherit from is the same method twice -- with the
    #- added cost that a design's super() call resolved here rather
    #- than at the recipe.

    @classmethod
    def compile(cls):
        """The class as the spec dict the recipes consume."""
        cells = [v for base in _user_bases(cls)
                 for v in vars(base).values()
                 if isinstance(v, type) and issubclass(v, Stack)]
        cells.sort(key=lambda c: c._sidecar_index)
        #- a pair is two columns
        cells = [h for c in cells for h in (
            getattr(c, "halves", ()) or (c,))]
        guarded = [(s["net"], "the guard ring carries it")
                   for s in cls.supplies]

        spec = {}
        if cls._place:
            spec["place"] = cls._place
        subcells = []
        for c in cells:
            entry = {"name": c.__name__, "type": c.type, "cls": c}
            entry.update(_attrs(c, _SUBCELL_KEYS))
            if issubclass(c, _Matched):
                entry.setdefault("blocked", guarded)
            if issubclass(c, Block):
                from cicpy.core.hierarchy import group_match
                entry["match"] = group_match(c.groups)
                entry.setdefault("cell", c.__name__)
            #- A DECLARATION THAT CANNOT CLAIM ANYTHING IS DROPPED, not
            #- warned about and kept. `plan_from_netlist` reads
            #- `s["match"]` and compiles it, so a subcell with none is
            #- a KeyError and one with a broken regex is an re.error --
            #- the whole build dies for a typo in one class, and the
            #- message names neither the cell nor the subcell.
            if not entry.get("match"):
                log.warning(f"{cls.__name__}.{c.__name__}: no match "
                            f"regex; the subcell claims no instances "
                            f"and is dropped")
                continue
            try:
                re.compile(str(entry["match"]))
            except re.error as e:
                log.error(f"{cls.__name__}.{c.__name__}: bad match "
                          f"regex {entry['match']!r}: {e}; dropped")
                continue
            _warn_absolute_wires(f"{cls.__name__}.{c.__name__}", entry)
            subcells.append(entry)
        spec["subcells"] = subcells
        if cls.dissolve:
            spec["dissolve"] = list(cls.dissolve)
        if cls.rows:
            spec["rows"] = [
                [_name(n) for r in row for n in (
                    getattr(r, "halves", ()) or (r,))] for row in cls.rows]
        if cls.supplies:
            spec["supplies"] = cls.supplies
        if cls.routes is not None:
            spec["hier"] = {"channel": cls.channel,
                            "routes": _normalize_routes(cls.routes)}
        return spec


def _name(x):
    """A subcell reference as its name: the class itself, or a str."""
    return x if isinstance(x, str) else x.__name__


def _normalize_routes(routes):
    """The top's routes with class refs turned to names: drops accept
    the classes for the NameError guarantee, the assembly keys its
    overrides by instance name."""
    out = []
    for r in routes:
        r = dict(r)
        drops = []
        for d in r.get("drops") or []:
            if isinstance(d, dict):
                d = dict(d)
                d["inst"] = _name(d["inst"])
            else:
                d = [_name(d[0])] + list(d[1:])
            drops.append(d)
        if "drops" in r:
            r["drops"] = drops
        out.append(r)
    return out


def _warn_absolute_wires(where, entry):
    """A `wires` block holding a COORDINATE, said where it is written.

    An anchor -- trunktab, trunkright, trunkleft -- is recomputed from
    the net's own pins every run, so it survives a resize and another
    technology and it says why the wire is there. A trunkx does none of
    that, and it cannot even be checked: the fingerprint that guards a
    wires block is translation-invariant by design, so a coordinate
    resolved against another placement replays silently. That happened
    to three blocks in one design and was found only by measuring the
    geometry.

    The router writes anchors now (mazerouter.anchored_options), so a
    coordinate here is either hand-typed or generated before that --
    both worth saying out loud. Not an error: a trunk that genuinely
    lies on no pin anchor has nothing else to be yet.
    """
    for w in (entry.get("wires") or []):
        if len(w) < 4:
            continue
        m = re.search(r"(trunkx|bandy)=?(-?\d+)", str(w[3]))
        if m:
            log.warning(
                f"{where}: {w[0]} is wired to the coordinate "
                f"{m.group(0)}. A coordinate survives neither a resize "
                f"nor another technology, and a stale one replays "
                f"without complaint -- prefer trunktab / trunkright / "
                f"trunkleft, which the router now emits.")


class ClassicSidecar(Exception):
    """A sidecar of plain functions, where a class is wanted."""


#- `cicpy sch2mag --classic` sets it: build with a sidecar of plain
#- functions. For a design that is finished and shall not be changed.
allow_classic = False

HOOKS = ("beforePlace", "afterPlace", "beforeRoute", "afterRoute",
         "beforePaint", "afterPaint", "beforePorts", "afterPorts")


def check_classic(mod, name, hooks=HOOKS + ("data",)):
    """Raise ClassicSidecar if `mod` is a sidecar of plain functions.

    A module with none of the hooks says nothing about the layout. That
    is the old empty template, and it is let through.
    """
    if mod is None or allow_classic or sidecar_from_module(mod):
        return
    found = [h for h in hooks if getattr(mod, h, None) is not None]
    if not found:
        return
    hook = next((h for h in found if h != "data"), "afterPlace")
    raise ClassicSidecar(f"""{name}.py is a sidecar of plain functions \
({', '.join(found)}), and cicpy wants a class:

    from cicpy.sidecar import SidecarCell


    class {class_name(name)}(SidecarCell):

        def {hook}(self, layout):
            super().{hook}(layout)
            ...

Nothing is built, and the layout that is there is not touched. A finished
design that shall not be changed can be built as it is with --classic:

    make mag CELL={name} OPT=--classic
""")


def class_name(cell):
    """A cell's name as the name of a class."""
    name = re.sub(r"\W", "_", cell)
    return name if name.isidentifier() else "CELL_" + name


def sidecar_from_module(mod):
    """The module's SidecarCell class -- or None.

    The CLASS, not an instance: the caller registers it with the
    Design and the framework instantiates it as the cell being built
    (see cic.py). None when the module defines no SidecarCell
    subclass of its own, which is what makes detection safe: a
    classic pycell that happens to import this module is still a
    classic pycell. When several are defined, the one named like the
    module wins.
    """
    cands = [v for v in vars(mod).values()
             if isinstance(v, type) and issubclass(v, SidecarCell)
             and v is not SidecarCell
             and getattr(v, "__module__", None) == mod.__name__]
    if not cands:
        return None
    for c in cands:
        if c.__name__ == mod.__name__:
            return c
    if len(cands) > 1:
        log.warning(f"{mod.__name__}: {len(cands)} SidecarCell "
                    f"classes and none named like the module; "
                    f"taking {cands[0].__name__}")
    return cands[0]


def import_beside(dirname, name, reload=False):
    """Import <dirname>/<name>.py the pycell way, or None.

    THE one lookup -- dirname + name + ".py", dirname on sys.path,
    import through sys.modules -- shared by the sidecar loader, the
    per-stack pycell runner and cic.py's own pycell import, which
    each used to carry their own copy with drifted guards. `reload`
    re-executes the module (the per-stack runner wants edits picked
    up between runs); everything else reuses what is loaded.
    """
    import importlib
    dirname = dirname or ""
    if not os.path.exists(os.path.join(dirname, name + ".py")):
        return None
    if dirname and dirname not in sys.path:
        sys.path.append(dirname)
    try:
        mod = importlib.import_module(name)
        if reload:
            mod = importlib.reload(mod)
    except Exception as e:
        #- A FILE THAT EXISTS AND WILL NOT IMPORT IS A HARD ERROR.
        #- Returning None means "there is no pycell here", and the
        #- build then goes on to place the cell some other way -- for
        #- a sidecar, that is the flat fallback, which quietly
        #- OVERWRITES a good layout with a wrong one. Measured: a
        #- stray indent in LELO_TEMP.py, and the top came out as
        #- eleven devices in a column with every block dissolved.
        #- A file that is not there is still None; one that is there
        #- and broken stops the run.
        log.error(f"{name}.py: import failed: {e}")
        raise
    return mod


def load_sidecar_class(dirname, name):
    """The SidecarCell class declared by <dirname>/<name>.py, or None.

    None when there is no file, the import fails (loudly, in the
    log), or the module is a classic pycell rather than a sidecar.
    """
    mod = import_beside(dirname, name)
    if mod is None:
        return None
    check_classic(mod, name)
    return sidecar_from_module(mod)


def load_sidecar_spec(dirname, name):
    """The compiled spec of <dirname>/<name>.py, or None."""
    cls = load_sidecar_class(dirname, name)
    return None if cls is None else cls.compile()
