"""Gate contacts and vertical wires on the cell's own columns.

A column is one ROUTE.horizontalgrid, counted from the middle of the
cell, so column 0 is the middle and -3 and 3 are mirror images. All
sizes are rules. A rule for the smallest contact is used where the
technology has one (minwidth, minspace, <cut>minenclosure), and the
usual rule where it has not.
"""
from .rect import Rect
from .rules import Rules

CUTS = 2          # never a single cut


def rule(layer, *names):
    r = Rules.getInstance()
    for n in names:
        if r.hasRule(layer, n):
            return int(r.get(layer, n))
    return 0


def _drawnCut(lower):
    "the cut above `lower`: the layer with the rules, and the one to draw"
    r = Rules.getInstance()
    name = r.getNextLayer(lower)
    l = r.getLayer(name)
    if not getattr(l, "alias", "") and r.getLayer("P" + name):
        return name, "P" + name
    return name, name


def cutSize(cut):
    w = rule(cut, "minwidth", "width")
    s = rule(cut, "minspace", "space")
    return w, CUTS * w + (CUTS - 1) * s, w + s


def enclosure(layer, cut):
    "(smallest, the one needed in one direction)"
    return (rule(layer, cut + "minenclosure", cut + "enclosure", "enclosure"),
            rule(layer, cut + "minencOpposite", cut + "encOpposite", "enclosure"))


def gateContact(gate, x, side):
    """Two cuts side by side over a gate, one edge of the poly pad flush
    with the gate. Returns the rects; the last one is the metal."""
    cut, draw = _drawnCut("PO")
    metal = Rules.getInstance().getNextLayer(cut)
    w, l, step = cutSize(cut)
    pe, po = enclosure("PO", cut)
    me, mo = enclosure(metal, cut)
    h = w + 2 * pe
    y = gate.y2 - h if side == "low" else gate.y1
    c = y + pe
    out = [Rect("PO", x - l // 2 - po, y, l + 2 * po, h)]
    for k in range(CUTS):
        out.append(Rect(draw, x - l // 2 + k * step, c, w, w))
    out.append(Rect(metal, x - l // 2 - mo, c - me, l + 2 * mo, w + 2 * me))
    return out


def viaPad(lower, x, wire, side, tall=False):
    """Two cuts on top of each other, on a horizontal wire: the pad
    starts flush with one edge of the wire and grows up or down.
    `tall` puts the larger enclosure above and below the cuts, which
    makes the pad narrow. Returns (rects, pad on lower, pad on upper)."""
    cut, draw = _drawnCut(lower)
    upper = Rules.getInstance().getNextLayer(cut)
    w, l, step = cutSize(cut)
    le, lo = enclosure(lower, cut)
    if tall:
        le, lo = lo, le
    ue, uo = enclosure(upper, cut)
    h = l + 2 * le
    y = wire.y1 if side == "high" else wire.y2 - h
    if side == "middle":
        y = int(wire.centerY()) - h // 2
    low = Rect(lower, x - w // 2 - lo, y, w + 2 * lo, h)
    cuts = [Rect(draw, x - w // 2, y + le + k * step, w, w)
            for k in range(CUTS)]
    up = Rect(upper, x - w // 2 - ue, y + le - uo, w + 2 * ue, l + 2 * uo)
    return [low] + cuts + [up], low, up


def flatVia(lower, x, wire):
    """Two cuts side by side, in the middle of a horizontal wire. Nothing
    sticks out from a wire that is at least as high as the pad."""
    cut, draw = _drawnCut(lower)
    upper = Rules.getInstance().getNextLayer(cut)
    w, l, step = cutSize(cut)
    le, lo = enclosure(lower, cut)
    ue, uo = enclosure(upper, cut)
    y = int(wire.centerY()) - w // 2
    low = Rect(lower, x - l // 2 - lo, y - le, l + 2 * lo, w + 2 * le)
    cuts = [Rect(draw, x - l // 2 + k * step, y, w, w) for k in range(CUTS)]
    up = Rect(upper, x - l // 2 - uo, y - ue, l + 2 * uo, w + 2 * ue)
    return [low] + cuts + [up], low, up


def gap(a, b):
    dx = max(a.x1 - b.x2, b.x1 - a.x2)
    dy = max(a.y1 - b.y2, b.y1 - a.y2)
    if dx > 0 and dy > 0:
        return (dx * dx + dy * dy) ** 0.5
    return max(dx, dy)
