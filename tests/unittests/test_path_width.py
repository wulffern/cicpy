"""`wide` on a declared path counts normal wire widths of the technology."""
import os
import unittest

TECH = os.path.join(os.path.dirname(__file__), "..", "transpile",
                    "demo.tech")


class PathWidth(unittest.TestCase):

    def test_wide_counts_wire_widths(self):
        from cicpy.core.layoutcell import LayoutCell
        from cicpy.core.rules import Rules
        from cicpy.core.sidecarcell import SidecarPycell
        rules = Rules(TECH)
        layout = LayoutCell()
        widest = max(rules.get(m, "width") for m in layout._metalStack()
                     if rules.hasRule(m, "width"))
        self.assertEqual(SidecarPycell.pathWidth({"wide": 3}, layout), 3 * widest)
        self.assertEqual(SidecarPycell.pathWidth({"width": 700}, layout), 700)
        self.assertIsNone(SidecarPycell.pathWidth({}, layout))


if __name__ == "__main__":
    unittest.main()
