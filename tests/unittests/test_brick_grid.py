"""place = {"grid": 8}: the short tap, the fills, the snapped gaps.

Synthetic cells only -- the numbers are rey_atr's (4 um device rows,
a 2.4 um tap and a 2.0 um short one, an 8 um grid) because that is the
library the grid was measured on, but nothing is loaded from it.
"""
import logging
import unittest

from cicpy.core.instance import Instance
from cicpy.core.layoutcell import LayoutCell
from cicpy.core.rect import Rect
from cicpy.core.sidecarcell import check_on_grid, grid_of, snap_up

UM = 10000
DEV = "NCH_11C5F0"


class _Lib:
    """The design a column looks its tap cells up in."""

    def __init__(self, heights):
        self.cells = {}
        for name, h in heights.items():
            c = LayoutCell()
            c.name = name
            c.add(Rect("M1", 0, 0, 8 * UM, h))
            c.updateBoundingRect()
            self.cells[name] = c

    def getLayoutCell(self, name):
        return self.cells.get(name)


def column(n, lib, dev_h=4 * UM):
    layout = LayoutCell()
    layout.parent = lib
    group = layout.makeCellGroup("nmos")
    insts = []
    for k in range(n):
        inst = Instance()
        inst.instanceName = f"xa{k}"
        inst.name = inst.cell = DEV
        layout.add(inst)
        inst.setPoint1(0, 0)
        inst.setPoint2(8 * UM, dev_h)
        insts.append(inst)
    st = group.addStack("col", insts, preserveOrder=True)
    st.stack()
    return layout, st


def lib(short=True, dev_h=4 * UM):
    heights = {DEV: dev_h,
               "NCH_11CTAPBOT": 24000, "NCH_11CTAPTOP": 24000}
    if short:
        heights.update({"NCH_11CTAPBOTS": 20000, "NCH_11CTAPTOPS": 20000})
    return _Lib(heights)


def tall(st):
    col = list(st.instances) + list(st.tap_instances)
    return max(int(i.y2) for i in col) - min(int(i.y1) for i in col)


class SnapTest(unittest.TestCase):

    def test_no_grid_is_the_old_arithmetic(self):
        #- int(), not round(): a cell that does not opt in must not
        #- move, and the callers truncated
        self.assertEqual(snap_up(0.57 * UM, 0), int(0.57 * UM))
        self.assertEqual(grid_of({}, UM), (0, 0))
        self.assertEqual(grid_of({"place": {"channel": 6}}, UM), (0, 0))

    def test_rounds_up_to_whole_units(self):
        g, gy = grid_of({"place": {"grid": 8}}, UM)
        self.assertEqual((g, gy), (8 * UM, 8 * UM))
        self.assertEqual(snap_up(4 * UM, g), 8 * UM)
        self.assertEqual(snap_up(8 * UM, g), 8 * UM)
        self.assertEqual(snap_up(8.1 * UM, g), 16 * UM)
        self.assertEqual(snap_up(0, g), 0)

    def test_a_pair_is_x_and_y(self):
        #- 8 um columns counted in 4 um rows: an even column is on it
        g = grid_of({"place": {"grid": [8, 4]}}, UM)
        self.assertEqual(g, (8 * UM, 4 * UM))
        log = logging.getLogger("brickgrid")
        self.assertTrue(check_on_grid(log, "c", 8 * UM, 12 * UM, g, UM))
        with self.assertLogs(log, level="ERROR"):
            self.assertFalse(check_on_grid(log, "c", 12 * UM, 12 * UM, g, UM))

    def test_off_grid_is_an_error(self):
        log = logging.getLogger("brickgrid")
        g = (8 * UM, 8 * UM)
        with self.assertLogs(log, level="ERROR") as cm:
            ok = check_on_grid(log, "column x", 8 * UM, 12.8 * UM, g, UM)
        self.assertFalse(ok)
        self.assertIn("12.80", cm.output[0])
        self.assertTrue(check_on_grid(log, "column x", 16 * UM, 24 * UM, g, UM))
        #- and without a grid there is nothing to be off
        self.assertTrue(check_on_grid(log, "column x", 1, 1, (0, 0), UM))


class TapTest(unittest.TestCase):

    def test_default_tap_is_unchanged(self):
        _, st = column(5, lib())
        st.addTaps()
        self.assertEqual(sorted(i.cell for i in st.tap_instances),
                         ["NCH_11CTAPBOT", "NCH_11CTAPTOP"])
        bot = next(i for i in st.tap_instances if i.cell.endswith("BOT"))
        self.assertEqual(int(bot.y1), -24000)
        self.assertEqual(tall(st), 5 * 4 * UM + 48000)      # 24.8 um

    def test_short_tap_makes_whole_rows(self):
        _, st = column(5, lib())
        st.addTaps(short=True)
        self.assertEqual(sorted(i.cell for i in st.tap_instances),
                         ["NCH_11CTAPBOTS", "NCH_11CTAPTOPS"])
        bot = next(i for i in st.tap_instances if i.cell.endswith("BOTS"))
        self.assertEqual(int(bot.y1), -20000)
        self.assertEqual(tall(st), 24 * UM)                 # 3 bricks

    def test_missing_short_tap_falls_back_loudly(self):
        layout, st = column(5, lib(short=False))
        with self.assertLogs(layout.log, level="ERROR") as cm:
            st.addTaps(short=True)
        self.assertIn("NCH_11CTAPBOTS", cm.output[0])
        self.assertEqual(sorted(i.cell for i in st.tap_instances),
                         ["NCH_11CTAPBOT", "NCH_11CTAPTOP"])


class PadTest(unittest.TestCase):

    def fills(self, st):
        return sorted(i.instanceName for i in st.instances
                      if i.instanceName.startswith("xfill_"))

    def test_row_grid_needs_no_fill_at_all(self):
        #- grid [8, 4]: with the short tap every count is whole rows
        for n in (1, 2, 3, 4, 6):
            _, st = column(n, lib())
            self.assertEqual(st.padToGrid(4 * UM), 0, n)

    def test_odd_count_needs_nothing(self):
        for n in (1, 3, 5, 7):
            _, st = column(n, lib())
            self.assertEqual(st.padToGrid(8 * UM), 0, n)
            self.assertEqual(self.fills(st), [])

    def test_even_count_takes_one_fill(self):
        for n in (2, 4, 6):
            _, st = column(n, lib())
            self.assertEqual(st.padToGrid(8 * UM), 1, n)
            self.assertEqual(self.fills(st), ["xfill_col_0"])
            st.addTaps(short=True)
            self.assertEqual(tall(st) % (8 * UM), 0)
            self.assertEqual(tall(st), (n + 2) * 4 * UM)

    def test_fills_number_on_from_the_ones_there(self):
        #- two fills from the netlist, then the grid's: the first two
        #- must stay where they are (a second lookup by name moves it)
        _, st = column(2, lib())
        st.fillDummyTransistors(None, direction="bottom", count=2)
        before = {i.instanceName: (int(i.x1), int(i.y1))
                  for i in st.instances}
        self.assertEqual(st.padToGrid(8 * UM), 1)           # 4 -> 5
        self.assertEqual(self.fills(st),
                         ["xfill_col_0", "xfill_col_1", "xfill_col_2"])
        for i in st.instances:
            if i.instanceName in before:
                self.assertEqual((int(i.x1), int(i.y1)),
                                 before[i.instanceName])
        #- and a second run finds the column already there
        self.assertEqual(st.padToGrid(8 * UM), 0)

    def test_a_device_that_cannot_reach_the_grid(self):
        #- 3.2 um rows: 3.2 n + 4.0 is never a multiple of 8.0
        _, st = column(2, lib(dev_h=32000), dev_h=32000)
        self.assertEqual(st.padToGrid(8 * UM), -1)
        self.assertEqual(self.fills(st), [])

    def test_untapped_column_pads_to_its_own_rows(self):
        #- no tap cells at all (a cap bank): the devices alone count
        _, st = column(3, _Lib({DEV: 4 * UM}))
        self.assertEqual(st.padToGrid(8 * UM), 1)


if __name__ == "__main__":
    unittest.main()
