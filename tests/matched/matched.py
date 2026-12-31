#!/usr/bin/env python3
"""Pairs and mirrors of many sizes, through the whole flow.

Makes a library of small cells that use DiffPair and Mirror, and runs layout,
DRC in magic and in KLayout, and LVS on each. It needs the PDK, and
rey_atr_sky130a and tech_sky130A beside cicpy, so it is not a part of
`make test`.

    python3 matched.py            all the sizes
    python3 matched.py -k H11     those with H11 in their name
"""
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import click

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "src"))
from cicpy.eda.schgen import Sheet, bus  # noqa: E402

log = logging.getLogger("matched")
LIB = "MATCHED_SKY130A"
BUILD = HERE / "build" / "ip"
IP = BUILD / "matched_sky130a"
SUPPLY = {"P": "VDD_1V8", "N": "VSS"}

#- (type, units on each side, height of the column)
PAIRS = [(t, n, 7) for t in "NP" for n in range(1, 7)] + [
    ("N", 1, 3), ("N", 3, 5), ("P", 3, 5), ("P", 4, 11), ("N", 8, 11),
    ("P", 8, 11)]
#- (type, diodes, outputs, height)
MIRRORS = [(t, d, o, 7) for t in "NP"
           for d, o in ((1, 1), (1, 4), (2, 2), (4, 1), (3, 4))] + [
    ("N", 1, 2, 3), ("P", 1, 3, 5), ("N", 4, 5, 11), ("P", 2, 8, 11),
    ("N", 0, 5, 7), ("P", 0, 6, 7)]


class Cell:
    "A schematic of transistors of one type, and its sidecar."

    def __init__(self, name, kind, pins):
        self.name, self.kind, self.rail = name, kind, SUPPLY[kind]
        pdk = Path(os.environ["PDK_ROOT"]) / "sky130A/libs.tech/xschem"
        self.sheet = Sheet(name, pins + [(self.rail, "in")],
                           [str(IP / "design"), str(pdk)], name)

    def put(self, size, name, x, y, n=1, g=None, s=None, d=None):
        r = self.rail
        self.sheet.inst(f"REY_ATR_SKY130A/REYATR_{self.kind}CH_{size}.sym",
                        bus(name, n) if n > 1 else name, x, y, G=g or r,
                        S=s or r, D=d or r, B=r)

    def fill(self, name, x, n):
        if n:
            self.put("8C5F0", name + ("_0" if n == 1 else ""), x, 100, n)

    def write(self, uses, inside):
        lib = IP / "design" / LIB
        self.sheet.write(str(lib))
        (lib / f"{self.name}.py").write_text(f'''"""{self.name}, made by {Path(__file__).name}"""
from cicpy.sidecar import {uses}, SidecarCell


class {self.name}(SidecarCell):
    place = {{"grid": 8}}

    class part({uses}):
        group = "{self.kind.lower()}mos"
{inside}
    rows = [[part]]
    supplies = [{{"net": "{self.rail}"}}]
    routes = []
''')
        return self.name


def named(name, n):
    return f'r"{name}<\\d>"' if n > 1 else f'"{name}"'


def pair(kind, n, height):
    c = Cell(f"PAIR_{kind}{n}_H{height}", kind, [
        ("GA", "in"), ("GB", "in"), ("S", "inout"), ("DA", "out"),
        ("DB", "out")])
    for x, side, k in ((-1200, "a", 1), (-700, "b", 2)):
        gate = "G" + side.upper()
        c.put("8C5F0", f"x_in_{side}", x, -400, n, gate, "S",
              "D" + side.upper())
        c.put("2C5F0", f"x_off{k}", x, -150, d=gate)
        c.fill(f"xfill_part_{side}", x, height - n - 1)
    return c.write("DiffPair", f'''        a, b = {named("x_in_a", n)}, {named("x_in_b", n)}
        off = "x_off1", "x_off2"
''')


def mirror(kind, d, o, height):
    c = Cell(f"MIRROR_{kind}{d}_{o}_H{height}", kind,
             [("I", "inout"), ("O", "out")])
    #- without a diode the gate comes from outside
    if d:
        c.put("8C5F0", "x_dio", -1200, -400, d, "I", None, "I")
    else:
        c.put("2C5F0", "x_off", -1200, -400, d="I")
    c.put("8C5F0", "x_out", -900, -400, o, "I", None, "O")
    c.fill("xfill_part", -600, height - max(d, 1) - o)
    return c.write("Mirror", f'''        {f"diode, out = {named('x_dio', d)}," if d else 'off, out = "x_off",'} {named("x_out", o)}
''')


def library(atr):
    "An IP of its own, with links to the technology and the transistors."
    shutil.rmtree(BUILD, ignore_errors=True)
    (IP / "work").mkdir(parents=True)
    (IP / "design" / LIB).mkdir(parents=True)
    beside = HERE.parents[2]
    (BUILD / "tech_sky130A").symlink_to(beside / "tech_sky130A")
    (IP / "tech").symlink_to("../tech_sky130A")
    (IP / "design/REY_ATR_SKY130A").symlink_to(
        Path(atr).resolve() if atr else
        beside / "rey_atr_sky130a/design/REY_ATR_SKY130A")
    for f in ("rey_atr_sky130a", "rey_tr_sky130a"):
        (BUILD / f).symlink_to(beside / f)
    (IP / "work/Makefile").write_text(
        f"PREFIX=\nLIB={LIB}\nCELL=NONE\ninclude ../tech/make/core.make\n")
    (IP / "work/xschemrc").write_text("source ../tech/xschem/xschemrc\n"
                                      "append XSCHEM_LIBRARY_PATH :../design\n")
    shutil.copy(beside / "rey_atr_sky130a/work/.magicrc", IP / "work/.magicrc")
    (IP / "config.yaml").write_text((beside / "rey_atr_sky130a/config.yaml")
                                    .read_text())


def flow(name):
    "What is wrong with the cell, as a list."
    bin_ = BUILD / "bin"
    if not bin_.exists():
        bin_.mkdir()
        (bin_ / "cicpy").write_text(
            f'#!/bin/sh\nexec {sys.executable} -c '
            f'"from cicpy.cic import cli; cli()" "$@"\n')
        (bin_ / "cicpy").chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}",
               PYTHONPATH=str(HERE.parents[1] / "src"))

    def make(what):
        r = subprocess.run(["make", what, f"CELL={name}"], cwd=IP / "work",
                           env=env, capture_output=True, text=True)
        return r.returncode, re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr)

    make("xsch")
    code, out = make("mag")
    (IP / "work" / f"{name}.log").write_text(out)
    if code:
        return ["no layout"]
    bad = [w for w in ("ERROR", "without a mirror image") if w in out]
    if name.startswith("PAIR") and "the metal is a mirror" not in out:
        bad.append("no answer from the mirror check")
    bad += [] if "DRC OK" in make("drc")[1] else ["DRC"]
    make("gds")
    bad += [] if "KDRC OK" in make("kdrc")[1] else ["KDRC"]
    make("cdl")
    make("lvs")
    report = IP / "work/lvs" / f"{name}_lvs.log"
    ok = report.exists() and "Circuits match uniquely" in report.read_text()
    return bad + ([] if ok else ["LVS"])


@click.command()
@click.option("-k", "only", default="", help="Only cells with this in the name")
@click.option("--atr", default="", help="Another REY_ATR_SKY130A directory")
def main(only, atr):
    """Make the cells, and run the flow on each."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    library(atr)
    names = [pair(*p) for p in PAIRS] + [mirror(*m) for m in MIRRORS]
    failed = 0
    for name in names:
        if only in name:
            bad = flow(name)
            failed += bool(bad)
            log.info(f"{name:<20} {', '.join(bad) or 'OK'}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
