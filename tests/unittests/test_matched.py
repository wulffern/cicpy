"""DiffPair and Mirror: what a sidecar compiles to, and the mirror check.

The layout itself needs a transistor library, see tests/matched. The placement
is the one tests/lean/Matched.lean is about.
"""
import re
import unittest

from cicpy.sidecar import (DiffPair, Mirror, SidecarCell, Stack, _unmirrored)


class Amp(SidecarCell):
    class first(Stack):
        match = r"^xz$"

    class pair(DiffPair):
        group = "pmos"
        a, b = r"xin_a<\d>", r"xin_b<\d>"
        off = "xoff1", "xoff2"
        below = [("xcas1", "xcas2")]
        above = [("xout1", "xout2")]

    class mir(Mirror):
        group = "nmos"
        diode, out = r"xdio<\d>", "xo"
        below = ["xpd"]

    class src(Mirror):
        out, off = [r"xsrc<\d>", "xs1"], "xtie"
        above = ["xsu"]

    rows = [[first, pair, mir]]
    supplies = [{"net": "VSS"}]


class Old(SidecarCell):
    class pair(DiffPair):
        match = r"^xd[12]$"
    rows = [[pair]]


def rows_of(entry, names):
    "The names from the bottom up, as the stack places them."
    out = []
    for p in entry["order"]:
        out += [n for n in sorted(names) if re.fullmatch(p, n)]
    return out


class Matched(unittest.TestCase):

    def setUp(self):
        self.spec = Amp.compile()
        self.sub = {e["name"]: e for e in self.spec["subcells"]}

    def test_a_pair_is_two_columns_beside_each_other(self):
        self.assertEqual(self.spec["rows"],
                         [["first", "pair_a", "pair_b", "mir"]])
        self.assertEqual(self.sub["pair_a"]["type"], "diffpair")
        self.assertEqual(self.sub["pair_b"]["group"], "pmos")

    def test_unit_i_of_a_and_of_b_have_the_same_row(self):
        for n in range(1, 9):
            col = {}
            for s, k in (("a", 1), ("b", 2)):
                names = [f"xin_{s}<{i}>" for i in range(n)] + [
                    f"xcas{k}", f"xoff{k}", f"xout{k}",
                    f"xfill_pair_{s}_0", f"xfill_pair_{s}_1"]
                self.assertTrue(all(re.match(self.sub[f"pair_{s}"]["match"], x)
                                    for x in names))
                col[s] = rows_of(self.sub[f"pair_{s}"], names)
            turned = [x.replace("_a", "_b").replace("1", "#").replace("2", "1")
                      .replace("#", "2") if not x.startswith(("xin", "xfill"))
                      else x.replace("_a", "_b") for x in col["a"]]
            self.assertEqual(turned, col["b"])
            #- the one that is off stands on the pair
            self.assertEqual(col["a"].index("xoff1"),
                             col["a"].index(f"xin_a<{n - 1}>") + 1)

    def test_a_mirror_is_one_column(self):
        m = self.sub["mir"]
        self.assertEqual(rows_of(m, ["xo", "xdio<1>", "xdio<0>", "xpd",
                                     "xfill_mir_0"]),
                         ["xfill_mir_0", "xpd", "xdio<0>", "xdio<1>", "xo"])
        self.assertFalse(re.match(m["match"], "xfill_mirror_0"))

    def test_a_mirror_without_a_diode(self):
        self.assertEqual(rows_of(self.sub["src"], ["xsu", "xtie", "xs1",
                                                   "xsrc<0>", "xsrc<1>"]),
                         ["xsrc<0>", "xsrc<1>", "xs1", "xtie", "xsu"])

    def test_the_guard_ring_has_the_supplies(self):
        self.assertEqual([n for n, _ in self.sub["mir"]["blocked"]], ["VSS"])
        self.assertNotIn("blocked", self.sub["first"])

    def test_with_match_it_is_one_column_as_before(self):
        spec = Old.compile()
        self.assertEqual(spec["rows"], [["pair"]])
        self.assertEqual([e["name"] for e in spec["subcells"]], ["pair"])
        self.assertEqual(Old._pairs(), [])


class Unmirrored(unittest.TestCase):

    def test_a_mirror_image_has_nothing_left(self):
        #- in two pieces on one side, and in one on the other
        self.assertEqual(_unmirrored(
            [(0, 0, 4, 10), (3, 0, 5, 10), (15, 0, 20, 10)], 20), 0)

    def test_across_the_middle(self):
        self.assertEqual(_unmirrored([(0, 0, 10, 10)], 10), 0)
        self.assertEqual(_unmirrored([(0, 0, 10, 10)], 14), 80)

    def test_both_sides_of_the_difference_count(self):
        self.assertEqual(_unmirrored([(0, 0, 2, 10)], 20), 40)
        self.assertEqual(_unmirrored([(0, 0, 2, 10), (18, 0, 20, 7)], 20), 12)


if __name__ == "__main__":
    unittest.main()
