"""The width of a straight wire.

It is that of its pins. ciccreator ignores routeWidth there, and object
files exist whose name is wider than the pins and others whose name is
thinner, so a compile has to ignore it too. wireWidth is the name that
both flows read.
"""
import os
import unittest

TECH = os.path.join(os.path.dirname(__file__), "..", "transpile",
                    "demo.tech")


class WireWidth(unittest.TestCase):

    def setUp(self):
        from cicpy.core.route import Route
        from cicpy.core.rules import Rules
        self.rules = Rules(TECH)
        self.compat = Route.compat

    def tearDown(self):
        from cicpy.core.route import Route
        Route.compat = self.compat

    def _height(self, options, compat):
        from cicpy.core.rect import Rect
        from cicpy.core.route import Route
        Route.compat = compat
        w = self.rules.get("M1", "width")
        a = Rect("M1", 0, 0, 4 * w, 3 * w)
        b = Rect("M1", 20 * w, 0, 4 * w, 3 * w)
        r = Route("A", "M1", [a], [b], options, "-")
        r.route()
        wires = [c for c in r.children
                 if c.isRect() and c.layer == "M1" and c.x2 - c.x1 > 10 * w]
        self.assertEqual(len(wires), 1)
        return (wires[0].y2 - wires[0].y1) / w

    def test_a_wire_to_the_left_covers_both_pins(self):
        from cicpy.core.rect import Rect
        from cicpy.core.route import Route
        Route.compat = "cicpy"
        w = self.rules.get("M1", "width")
        a = Rect("M1", 0, 0, 4 * w, 3 * w)
        b = Rect("M1", 20 * w, 0, 4 * w, 3 * w)
        for start, stop in ((a, b), (b, a)):
            r = Route("A", "M1", [start], [stop], "", "-")
            r.route()
            wire = max((c for c in r.children if c.isRect()),
                       key=lambda c: c.x2 - c.x1)
            self.assertEqual((wire.x1, wire.x2), (0, 24 * w))

    def test_the_pins_width(self):
        for compat in ("cicpy", "ciccreator"):
            self.assertEqual(self._height("", compat), 3)

    def test_route_width_is_not_read_in_a_compile(self):
        self.assertEqual(self._height("routeWidth=minwidth", "ciccreator"), 3)

    def test_wire_width_is_read_in_both(self):
        want = self.rules.get("M1", "minwidth") / self.rules.get("M1", "width")
        for compat in ("cicpy", "ciccreator"):
            self.assertEqual(self._height("wireWidth=minwidth", compat), want)


if __name__ == "__main__":
    unittest.main()
