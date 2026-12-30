"""A cell read from a .mag places its mirrored cells where Magic does.

Magic writes a mirrored `use` with the origin of the cell that was
mirrored: its right edge, or its upper one. Read as the lower left corner,
that puts the cell one width away, on top of the neighbour, and the
connectivity check reports shorts that are not there.
"""
import os
import tempfile
import unittest

from cicpy.core.rules import Rules
from cicpy.eda.magic import Layout

TECH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "..", "transpile", "demo.tech")

LEAF = """magic
tech demo
magscale 1 2
timestamp 1
<< metal1 >>
rect 100 200 300 400
<< properties >>
string FIXED_BBOX 0 0 1600 2560
<< end >>
"""
USE = """use LEAF  {name}
transform {t}
box 0 0 1600 2560
"""


class MirroredUse(unittest.TestCase):

    def _metal(self, transform):
        rules = Rules(TECH)
        #- the demo technology has no names for Magic
        rules.alias["metal1"] = rules.getLayer("M1")
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "LEAF.mag"), "w") as f:
                f.write(LEAF)
            with open(os.path.join(d, "TOP.mag"), "w") as f:
                f.write("magic\ntech demo\nmagscale 1 2\ntimestamp 1\n"
                        "<< checkpaint >>\n" + USE.format(name="x0", t=transform)
                        + "<< end >>\n")
            #- the reader remembers a cell by its name, not its folder
            from cicpy.eda import magic
            magic._USED.clear()
            top = Layout("demo")
            top.readFromFile(os.path.join(d, "TOP.mag"))
            r, = [r for r in top.flatMetal() if r.layer == "M1"]
            return [int(v) // 50 for v in (r.x1, r.y1, r.x2, r.y2)]

    def test_plain(self):
        self.assertEqual(self._metal("1 0 1000 0 1 0"), [1100, 200, 1300, 400])

    def test_mirrored_in_x(self):
        #- x becomes 3000 - x
        self.assertEqual(self._metal("-1 0 3000 0 1 0"),
                         [2700, 200, 2900, 400])

    def test_mirrored_in_y(self):
        self.assertEqual(self._metal("1 0 0 0 -1 5000"),
                         [100, 4600, 300, 4800])


if __name__ == "__main__":
    unittest.main()
