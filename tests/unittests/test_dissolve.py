"""A layout that is not divided as the schematic is.

`dissolve` opens blocks of the schematic, and the group in an instance
name (`xdiva` in `xdiva3`) says which column, and which block, it goes to.
"""
import re
import tempfile
import os
import unittest

SPICE = """
.subckt inv A Y VDD VSS
Xm0 Y A VDD VSS fet
.ends
.subckt osc CK VDD VSS
xstg<0> N1 N0 VDD VSS inv
xstg<1> N0 N1 VDD VSS inv
xdiva0 N1 CKN VDD VSS inv
xdiva1 CKN CK VDD VSS inv
.ends
.subckt div CK OUT VDD VSS
xdiva2 CK CKN VDD VSS inv
xdivb0 CKN OUT VDD VSS inv
.ends
.subckt top OUT VDD VSS
xosc CK VDD VSS osc
xdivn CK OUT VDD VSS div
.ends
"""


def read():
    import cicspi
    sp = cicspi.SpiceParser()
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t.spi")
        with open(path, "w") as f:
            f.write(SPICE)
        sp.parseFile(path)
    return sp


class Dissolve(unittest.TestCase):

    def _open(self):
        from cicpy.core.hierarchy import dissolve
        ckt = read()["top"]
        dissolve(ckt, ["xosc", "xdivn"])
        return {i.name: i.nodes for i in ckt.instances}, ckt

    def test_devices_keep_their_names(self):
        insts, _ = self._open()
        self.assertEqual(sorted(insts), ["xdiva0", "xdiva1", "xdiva2",
                                         "xdivb0", "xstg<0>", "xstg<1>"])

    def test_a_net_is_renamed_only_when_two_blocks_have_it(self):
        insts, _ = self._open()
        self.assertEqual(insts["xdiva0"][:2], ["N1", "xosc_CKN"])
        self.assertEqual(insts["xdiva2"][:2], ["CK", "xdivn_CKN"])

    def test_the_block_itself_is_not_changed(self):
        from cicpy.core.hierarchy import dissolve
        sp = read()
        dissolve(sp["top"], ["xosc"])
        self.assertEqual(sp["osc"].getInstance("xdiva0").nodes[1], "CKN")

    def test_the_same_name_twice_is_an_error(self):
        from cicpy.core.hierarchy import dissolve
        sp = read()
        sp["div"].instances[0].name = "xdiva1"
        with self.assertRaises(ValueError):
            dissolve(sp["top"], ["xosc", "xdivn"])

    def test_groups_make_the_blocks(self):
        from cicpy.core.hierarchy import group_match, plan_from_netlist
        _, ckt = self._open()
        plan = plan_from_netlist(ckt, [
            {"name": "blk_ring", "match": group_match(["xstg"]), "cell": "RING"},
            {"name": "blk_div", "match": group_match(["xdiva", "xdivb"]),
             "cell": "DIV"}], "top")
        self.assertEqual([e["name"] for e in plan], ["RING", "DIV"])
        self.assertEqual(plan[0]["ports"], ["N1", "VDD", "VSS"])
        self.assertIn("CK", plan[1]["internal"])

    def test_a_group_does_not_claim_a_longer_name(self):
        from cicpy.core.hierarchy import group_match
        rx = re.compile(group_match(["xdiv"]))
        self.assertTrue(rx.search("xdiv0"))
        self.assertTrue(rx.search("xdiv<3>"))
        self.assertFalse(rx.search("xdiva0"))


if __name__ == "__main__":
    unittest.main()
