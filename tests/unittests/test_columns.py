"""Gate contacts, via pads and tracks (core/columns.py).

What the logic cells of rey_tr stand on: two cuts everywhere, a contact
pad with one edge flush with the gate, and a via that stays inside its
wire. Any technology answers that, so the test uses cicpy's own.
"""
import os
import unittest

from cicpy.core.columns import (CUTS, cutSize, flatVia, gap, gateContact,
                                rule, viaPad)
from cicpy.core.rect import Rect
from cicpy.core.rules import Rules

TECH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "..", "transpile", "demo.tech")


class TestColumns(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        Rules(TECH)

    def _cuts(self, rects, *pads):
        return [r for r in rects if r.layer not in pads]

    def test_gate_contact_is_flush_and_has_two_cuts(self):
        gate = Rect("PO", 0, 10000, 20000, rule("PO", "width"))
        for side in ("low", "high"):
            rects = gateContact(gate, 5000, side)
            pad, metal = rects[0], rects[-1]
            self.assertEqual(len(self._cuts(rects, "PO", metal.layer)), CUTS)
            if side == "low":
                self.assertEqual(pad.y2, gate.y2)
                self.assertLessEqual(pad.y1, gate.y1)
            else:
                self.assertEqual(pad.y1, gate.y1)
                self.assertGreaterEqual(pad.y2, gate.y2)

    def test_gate_contact_is_centred_on_the_track(self):
        gate = Rect("PO", 0, 10000, 20000, rule("PO", "width"))
        for r in (gateContact(gate, 5000, "low")[0],
                  gateContact(gate, 5000, "low")[-1]):
            self.assertAlmostEqual((r.x1 + r.x2) / 2, 5000, delta=50)

    def test_via_pad_grows_from_one_edge_of_the_wire(self):
        wire = Rect("M1", 0, 0, 50000, 3000)
        rects, low, up = viaPad("M1", 20000, wire, "high")
        self.assertEqual(low.y1, wire.y1)
        rects, low, up = viaPad("M1", 20000, wire, "low")
        self.assertEqual(low.y2, wire.y2)
        self.assertEqual(len(self._cuts(rects, low.layer, up.layer)), CUTS)

    def test_flat_via_sits_in_the_middle_of_the_wire(self):
        wire = Rect("M1", 0, 0, 50000, 3000)
        rects, low, up = flatVia("M1", 20000, wire)
        self.assertAlmostEqual((low.y1 + low.y2) / 2, 1500, delta=50)
        cuts = self._cuts(rects, low.layer, up.layer)
        self.assertEqual(len(cuts), CUTS)
        self.assertEqual(cuts[0].y1, cuts[1].y1)
        w, _, step = cutSize("VIA1")
        self.assertEqual(cuts[1].x1 - cuts[0].x1, step)

    def test_gap(self):
        a = Rect("M1", 0, 0, 100, 100)
        self.assertEqual(gap(a, Rect("M1", 150, 0, 100, 100)), 50)
        self.assertLessEqual(gap(a, Rect("M1", 100, 0, 100, 100)), 0)
        self.assertEqual(gap(a, Rect("M1", 130, 140, 10, 10)), 50)


if __name__ == "__main__":
    unittest.main()
