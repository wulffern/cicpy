"""Metal over the supply rails and the guard rings.

The pin layer has a high resistance (locali in sky130), and the current of
the sources goes through the guard ring. `straps` lays the next metal over
the rails and the upright sides of the rings.
"""
import os
import unittest

from cicpy.core.instance import Instance
from cicpy.core.layoutcell import LayoutCell
from cicpy.core.port import Port
from cicpy.core.rect import Rect
from cicpy.core.rules import Rules

TECH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "..", "transpile", "demo.tech")
W, H, G = 80000, 40000, 9600


def cell(nets):
    """Columns of one device each: a guard ring, half of it on each side of
    the cell's edge, so neighbours share it."""
    top = LayoutCell()
    top.name = "TOP"
    for k, net in enumerate(nets):
        dev = LayoutCell()
        dev.name = f"DEV{k}"
        for x in (-G // 2, W - G // 2):
            dev.add(Rect("M1", x, 0, G, H))
        i = Instance()
        i.instanceName = f"xm{k}"
        i.setCell(dev)
        i.layoutcell = dev
        i.moveTo(k * W, 0)
        for name, r in (("B", Rect("M1", -G // 2, 0, G, H)),
                        ("S", Rect("M1", 20000, 0, 20000, 4000))):
            r.translate(k * W, 0)
            p = Port(net, rect=r)
            p.childName = name
            i.add(p)
        top.add(i)
    top.updateBoundingRect()
    return top


def boxes(top, layer):
    return sorted((int(r.x1), int(r.y1), int(r.x2), int(r.y2))
                  for r in top.children if r.isRect() and r.layer == layer
                  and not r.isPort())


class SupplyStraps(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        Rules(TECH)

    def test_guard_straps_cover_the_upright_sides(self):
        top = cell(["VDD", "VDD"])
        top.addGuardStraps("VDD")
        sides = boxes(top, "M2")
        self.assertIn((-G // 2, 0, G // 2, H), sides)
        self.assertIn((W - G // 2, 0, W + G // 2, H), sides)
        self.assertTrue(boxes(top, "VIA1"))

    def test_guard_straps_leave_other_nets_alone(self):
        top = cell(["VDD", "VDD"])
        top.addGuardStraps("VSS")
        self.assertEqual(boxes(top, "M2"), [])

    def rails(self, **kw):
        top = cell(["VSS", "VDD"])
        top.addColumnRails("VSS", "VDD", **kw)
        return top

    def test_rails_have_no_metal_unless_asked(self):
        self.assertEqual(boxes(self.rails(), "M2"), [])

    def test_rails_with_straps(self):
        top = self.rails(straps=["M2"])
        for net, side in (("VSS", "b"), ("VDD", "t")):
            r = top.named_rects[f"rail_{side}_{net}"]
            self.assertIn((int(r.x1), int(r.y1), int(r.x2), int(r.y2)),
                          boxes(top, "M2"))

    def test_a_shared_ring_is_left_to_the_neighbour(self):
        every = self.rails(straps=["M2"])
        left = min(b[0] for b in boxes(every, "M1") + [(-G // 2,)])
        top = self.rails(straps=["M2"], shared="left")
        space = Rules.getInstance().get("M2", "space")
        for layer in ("M2", "VIA1"):
            for b in boxes(top, layer):
                self.assertGreaterEqual(b[0], left + G + space)


if __name__ == "__main__":
    unittest.main()
