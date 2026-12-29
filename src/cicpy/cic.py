######################################################################
##        Copyright (c) 2020 Carsten Wulff Software, Norway 
## ###################################################################
## Created       : wulff at 2020-3-13
## ###################################################################
##  The MIT License (MIT)
## 
##  Permission is hereby granted, free of charge, to any person obtaining a copy
##  of this software and associated documentation files (the "Software"), to deal
##  in the Software without restriction, including without limitation the rights
##  to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
##  copies of the Software, and to permit persons to whom the Software is
##  furnished to do so, subject to the following conditions:
## 
##  The above copyright notice and this permission notice shall be included in all
##  copies or substantial portions of the Software.
## 
##  THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
##  IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
##  FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
##  AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
##  LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
##  OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
##  SOFTWARE.
##  
######################################################################

import importlib
import click
import os, re, sys
import cicpy as cic
import json
import cicspi
import yaml
import logging

from cicpy.logger import console, setupLogging

log = logging.getLogger("spi2mag")


def load_design(cicfile, includes=()):
    design = cic.Design()
    design.fromJsonFilesWithDependencies(cicfile, includes)
    return design

@click.group()
@click.pass_context
def cli(ctx):
    """ Python toolbox for Custom Integrated Circuit Creator (ciccreator). """
    ctx.ensure_object(dict)
    setupLogging(logging.DEBUG)

@cli.command("transpile")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("library")
@click.option("--layskill",is_flag=True,help="Write Skill Layout file ")
@click.option("--schskill",is_flag=True,help="Write Skill Schematic file ")
@click.option("--winfo",is_flag=True,help="Write Info file [ALPHA]")
@click.option("--rinfo",default="",help="Read Info file [ALPHA]")
@click.option("--verilog",is_flag=True,help="Write verilog file [EXPERIMENTAL]")
@click.option("--spice",is_flag=True,help="Write spice file ")
@click.option("--xschem",is_flag=True,help="Write xschem schematics")
@click.option("--magic",is_flag=True,help="Write magic layout")
@click.option("--smash",default=None,help="List of transistors to smash schematic hierarchy")
@click.option("--exclude",default="",help="Regex of cells to ignore")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
def transpile(ctx,cicfile,techfile,library,layskill,schskill,winfo,rinfo,verilog,spice,xschem,magic,smash,exclude,includes):
    """Translate .cic file into another file format (SKILL,SPECTRE,SPICE)"""

    rules = cic.Rules(techfile)
    design = load_design(cicfile, includes)

    _run_printers(design, rules, library,
                  layskill=layskill, schskill=schskill, winfo=winfo,
                  verilog=verilog, spice=spice, xschem=xschem, magic=magic,
                  smash=smash, exclude=exclude)


def _run_printers(design, rules, library, layskill=False, schskill=False,
                  winfo=False, verilog=False, spice=False, xschem=False,
                  magic=False, smash=None, exclude=""):
    """The transpile stage, on a design however it got here.

    Shared between `transpile` (design loaded from a .cic) and
    `compile` (design still in memory from the build) so a compile
    can emit its outputs without the write-then-reload round trip.
    """
    if(layskill):
        la = cic.SkillLayPrinter(library,rules)
        #la.exclude = exclude
        la.print(design)

    if(schskill):
        sc = cic.SkillSchPrinter(library,rules,smash)
        #sc.exclude = exclude
        sc.print(design)

    if(winfo):
        obj = cic.CellInfoPrinter(library,rules)
        obj.exclude = exclude
        obj.print(design)

    if(verilog):
        obj = cic.VerilogPrinter(library,rules)
        obj.exclude = exclude
        obj.print(design)

    if(spice):
        obj = cic.SpicePrinter(library,rules)
        #obj.exclude = exclude

        #- Print ngspice simulation netlist (.spice)
        obj.print(design)

        #- Print cdl netlist (.spi)
        obj.lastname = ".spi"
        obj.ngspice = False
        obj.print(design)

    if(xschem):
        obj = cic.XschemPrinter(library,rules)
        obj.exclude = exclude
        obj.print(design)

    if(magic):
        obj = cic.MagicPrinter(library,rules)
        obj.exclude = exclude
        obj.print(design)


@cli.command("jcell")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("cell")
@click.option("--child",default="",help="Show children")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
def jcell(ctx,cicfile,techfile,cell,child,includes):
    """Extract a cell from .cic """

    rules = cic.Rules(techfile)

    design = load_design(cicfile, includes)


    if(cell in design.jcells):
        obj = design.jcells[cell]
        if(child == "None"):
            obj["children"] = {}
        elif(child):
            nl = list()
            for c in obj["children"]:
                if(c["class"] == child):
                    nl.append(c)
            obj["children"] = nl

        console.print(json.dumps(obj,indent=4))
    else:
        console.print("\n".join(design.cellnames))


@cli.command("place")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("layoutfile")
@click.option("--circuit", default="diffpair")
@click.option("--pattern", default="")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
def place(ctx,cicfile,techfile,layoutfile,circuit,pattern,includes):
    """[Deprecated] Place a bunch of transistors according to pattern, outputs SKILL"""

    rules = cic.Rules(techfile)

    design = load_design(cicfile, includes)


    placer = cic.Placer(design,layoutfile,pattern)
    if(circuit == "diffpair"):
        placer.placeDiffPair()
    elif(circuit == "currentmirror"):
        log.warning("TODO: Implement current mirror specific placer")
    elif(circuit == "vertical"):
        placer.placeVertical()
    elif(circuit == "horizontal"):
        placer.placeHorizontal()
    else:
        log.warning(f"Could not find placer '{circuit}', using vertical")
        placer.place()
    placer.toCsv(layoutfile.replace(".csv","_place.csv"))
    placer.toSkill(layoutfile.replace(".csv",".il"))



@cli.command("minecraft")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("cell")
@click.option("--child",default="",help="Show children")
@click.option("--x",default=0,help="X coordinate")
@click.option("--y",default=0,help="Y coordinate")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
def minecraft(ctx,cicfile,techfile,cell,child,x,y,includes):
    """Make a mincraft script *.mc from *.cic """

    rules = cic.Rules(techfile)

    design = load_design(cicfile, includes)

    if(cell in design.cells):
        cell = design.cells[cell]

        mc = cic.MinecraftCellPrinter(rules,design,cell,x,y)
        buff = mc.clear()
        buff += mc.print()
        buff += mc.printCuts()

        with open(cell.name + ".mc","w") as fo:
            fo.write(buff)

    else:
        console.print("\n".join(design.cellnames))

@cli.command("svg")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("library")
@click.option("--scale",default=10,help="Scale")
@click.option("--x",default=100,help="X offset")
@click.option("--y",default=100,help="Y offset")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
def svg(ctx,cicfile,techfile,library,scale,x,y,includes):
    """Make an SVG"""

    rules = cic.Rules(techfile)

    design = load_design(cicfile, includes)

    svg = cic.SvgPrinter(library,rules,scale,x,y)
    svg.print(design)

@cli.command("cost")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("cell", required=False)
@click.option("--top", default=12, help="How many nets to list")
def cost(ctx, cicfile, techfile, cell, top):
    """What a cell's routing costs: wire length, vias, pieces.

    DRC and LVS both pass on a net that reached its pins by climbing
    two layers, crossing, and coming back down at every device. This
    is the number that says so.
    """
    from cicpy.core.wirecost import report
    rules = cic.Rules(techfile)
    um = 10000
    if rules.hasRule("ROUTE", "um"):
        um = int(rules.get("ROUTE", "um"))
    click.echo(report(cicfile, cell, um=um, top=top))


@cli.command("sch2mag")
@click.pass_context
@click.argument("lib")
@click.argument("cell")
@click.option("--libdir",default="../design/",help="Default directory of designs")
@click.option("--techlib",default="sky130A",help="Technology library")
@click.option("--xspace",default="0",help="Group X space")
@click.option("--yspace",default="0",help="Group Y space")
@click.option("--gbreak",default="10",help="Increment Y every gbreak groups")
@click.option("--check-connectivity", is_flag=True, help="Run full connectivity check after routing")
@click.option("--strict", is_flag=True, help="Check connectivity after every route and stop at the first short")
@click.option("--tech","techfile",default=None,help="Tech file (.tech); default ../tech/cic/<techlib>.tech. For an IP that keeps its own rules beside the shared technology.")
@click.option("--classic", is_flag=True, help="Accept a sidecar of plain functions, the old kind. For a finished design that shall not be changed.")
def xsch2mag(ctx,lib,cell,libdir,techlib,xspace,yspace,gbreak,check_connectivity,strict,techfile,classic):
    """Netlist a xschem to spice, and load file to Magic.

    ONE command for every cell, and one pass. The design file decides
    what the cell is made of:

      - its sidecar <CELL>.py is a SidecarCell subclass: devices,
        placed and routed. There is none: an empty one is written
      - a sidecar that holds Stack classes is made of SUBCELLS: it splits
        its own netlist, builds a cell per part and assembles them,
        all in this one command (see LayoutCell.hierarchy)

    A sidecar of plain functions, the old kind, is refused unless
    --classic is given.

    A hierarchical cell used to need `make subcells hier` by hand,
    with a generated <CELL>_HIER.spice and a second process between
    the two -- and built the flat way instead it SUCCEEDED, wrote a
    .mag and failed LVS with split nets, which reads as the design
    having broken rather than the command being wrong.
    """

    #- before the netlist: it takes longer than reading the sidecar
    _check_sidecar(libdir + lib, cell, classic)
    os.system(f"make xsch LIB={lib} CELL={cell}")

    spi = "xsch/" + cell + ".spice"

    _spi2mag(spi,lib,cell,libdir,techlib,xspace,yspace,gbreak,check_connectivity,strict,techfile)



@cli.command("spi2mag")
@click.pass_context
@click.argument("spi")
@click.argument("lib")
@click.argument("cell")
@click.option("--libdir",default="../design/",help="Default directory of designs")
@click.option("--techlib",default="sky130A",help="Technology library")
@click.option("--xspace",default="0",help="Group X space")
@click.option("--yspace",default="0",help="Group Y space")
@click.option("--gbreak",default="10",help="Increment Y every gbreak groups")
@click.option("--check-connectivity", is_flag=True, help="Run full connectivity check after routing")
@click.option("--strict", is_flag=True, help="Check connectivity after every route and stop at the first short")
@click.option("--tech","techfile",default=None,help="Tech file (.tech); default ../tech/cic/<techlib>.tech. For an IP that keeps its own rules beside the shared technology.")
@click.option("--classic", is_flag=True, help="Accept a sidecar of plain functions, the old kind. For a finished design that shall not be changed.")
def spi2mag(ctx,spi,lib,cell,libdir,techlib,xspace,yspace,gbreak,check_connectivity,strict,techfile,classic):
    """Translate a SPICE file to Magic"""
    _check_sidecar(libdir + lib, cell, classic)
    _spi2mag(spi,lib,cell,libdir,techlib,xspace,yspace,gbreak,check_connectivity,strict,techfile)



def _check_sidecar(dirname, cell, classic):
    """Refuse a sidecar of plain functions, before anything is touched."""
    from cicpy import sidecar
    sidecar.allow_classic = classic
    try:
        mod = sidecar.import_beside(dirname, cell)
    except Exception:
        #- it does not import: the build says so, and why
        return
    try:
        sidecar.check_classic(mod, cell)
    except sidecar.ClassicSidecar as e:
        raise click.ClickException(str(e))


def _spi2mag(spi,lib,cell,libdir,techlib,xspace,yspace,gbreak,check_connectivity=False,strict=False,techfile=None):
    """Build one cell, or leave nothing behind claiming to be it."""
    from cicpy.sidecar import ClassicSidecar
    try:
        return _spi2mag_build(spi,lib,cell,libdir,techlib,xspace,yspace,
                              gbreak,check_connectivity,strict,techfile)
    except ClassicSidecar as e:
        #- the sidecar of a stack. Nothing was built, so nothing is stale
        raise click.ClickException(str(e))
    except Exception:
        #- A BUILD THAT FAILED MUST NOT LEAVE LAST RUN'S ANSWER
        #- STANDING. Nothing is written until the printer runs at the
        #- very end, so anything that raises -- a sidecar that will
        #- not import, a NameError in beforeRoute -- leaves the
        #- PREVIOUS .mag and .cic in place, and every step after it
        #- (gds, cdl, lvs, drc) reads those and reports them, clean,
        #- as this build's. Measured: four rounds of "nothing changed"
        #- from a stray name in a sidecar, with LVS and DRC quoting a
        #- file from twenty minutes earlier.
        for ext in (".mag", ".cic"):
            stale = os.path.join(libdir + lib, cell + ext)
            try:
                os.remove(stale)
                log.error(f"{cell}{ext}: removed -- it is the previous "
                          f"build's and this one failed")
            except OSError:
                pass
        raise


def _spi2mag_build(spi,lib,cell,libdir,techlib,xspace,yspace,gbreak,check_connectivity=False,strict=False,techfile=None):

    techfile = techfile or f"../tech/cic/{techlib}.tech"
    log.info(f"Loading rules {techfile}")
    rules = cic.Rules(techfile)

    log.info(f"Finding Magic cells in {libdir}")
    design = cic.MagicDesign(techlib,rules)
    design.scanLibraryPath(libdir)
    design.primitive_cache_dir = os.path.join(libdir, lib, "_cicpy_primitives")
    try:
        from cicpy.pdk import register_default_providers
        register_default_providers(design)
    except Exception as ex:
        log.warning(f"Could not register primitive providers: {ex}")

    #- THE CELL IS THE SIDECAR. A <CELL>.py declaring a SidecarCell
    #- is registered BEFORE the read, so the cell the framework
    #- instantiates is an instance of the design's own class -- and
    #- it is handed to itself as the pycell below, which is what
    #- makes every hook the design declares run.
    #-
    #- ONE class, one object, one pass: what the cell is made of is
    #- the class's own business (see SidecarCell).
    dirname = libdir + lib + os.path.sep
    from cicpy.sidecar import load_sidecar_class
    _ensure_sidecar(dirname, cell)
    _side = load_sidecar_class(dirname, cell)
    if _side is not None:
        design.registerLayoutCellClass(cell, _side)

    log.info(f"Reading {spi}")
    lcell = design.readFromSpice(spi,cell)

    if("," in gbreak):
        lcell.place_gbreak = gbreak.split(",")
    else:
        lcell.place_gbreak = [int(gbreak)]

    if("," in xspace):
        lcell.place_xspace = list(map(lambda x: int(x),xspace.split(",")))
    else:
        lcell.place_xspace = [int(xspace)]

    if("," in yspace):
        lcell.place_yspace = list(map(lambda x: int(x),yspace.split(",")))
    else:
        lcell.place_yspace = [int(yspace)]
    lcell.place_given = True


    lcell.dirname = libdir + lib + os.path.sep

    pycell = None
    pycellData = None
    from cicpy.sidecar import SidecarCell, import_beside
    if isinstance(lcell, SidecarCell):
        #- the cell IS the sidecar, so it is its own pycell: the
        #- hooks the design declared are the cell's own methods and
        #- run against the object being built. One object, both
        #- passes.
        pycell = lcell
    else:
        #- only with --classic, or an old empty template
        pycell = import_beside(lcell.dirname, lcell.name)
    if pycell is not None:
        if(hasattr(pycell,"data")):
            pycellData = pycell.data

    lcell.strict_route = strict
    lcell.layout(pycell,pycellData)

    if check_connectivity:
        _report_route_shorts(lcell)
        _report_connectivity(lcell)

    #- Add cuts after the layout has been routed
    design.addCuts()

    obj = cic.MagicPrinter(libdir + lib,rules)
    #- EVERY cell the run built, subcells included: the parent holds
    #- an instance of each, so a .mag that is not written is a
    #- reference magic cannot resolve. There is one owner now -- this
    #- step -- where a parent pass and a subcell pass used to write
    #- the same files from different states and whichever ran last
    #- won, silently.
    obj.print(design)
    #for m in design.maglib.values():
        #if(m._lay is not None):

    _write_subcell_views(design,lcell,libdir,lib,rules)

    cicfile = libdir + lib + os.path.sep + lcell.name + ".cic"
    obj = design.toJson()

    #- Same boundary check as MagicPrinter: nothing off grid leaves cicpy
    cic.checkJsonOnGrid(obj,rules,output=cicfile)

    with open(cicfile,"w") as fo:
        fo.write(json.dumps(obj,indent=4))
        #fo.write(json.dumps(design.maglib["JNWTR_RPPO2"]._lay.toJson(),indent=4))


def _keep_only(names):
    """An exclude regex that keeps exactly `names` and nothing else.

    DesignPrinter filters by excluding, so "print only these" has to be
    said backwards. Built from the real names rather than a prefix: a
    prefix pattern also matches the parent, and the difference between
    the two is a generated schematic written over a hand-drawn one.
    """
    if not names:
        return ".*"
    alts = "|".join(re.escape(n) for n in sorted(names))
    return f"^(?!(?:{alts})$).*"


def _write_subcell_views(design,lcell,libdir,lib,rules):
    """The schematic and the .cic of each subcell this run built.

    The .mag files come out of the parent's own print -- they are
    ordinary cells of the design now. What still needs saying here is
    everything that is PER CELL: a .sch and .sym so the generated
    hierarchy can be opened and netlisted, and a self-contained .cic
    so the route tools can be pointed at one subcell alone.

    The parent is excluded by name, never by prefix: a prefix pattern
    matches the parent too, and the difference between the two is a
    generated schematic written over the hand-drawn source.
    """
    names = list(getattr(lcell, "subcells_built", []) or [])
    if not names:
        return
    keep = _keep_only(names)
    log.info(f"{lcell.name}: writing {len(names)} subcell"
             f"{'s' if len(names) != 1 else ''}")

    obj = cic.XschemPrinter(libdir + lib,rules)
    obj.exclude = keep
    #- The printer must KNOW every referenced cell before anything
    #- prints. symbolAndWrite returns SILENTLY when an instantiated
    #- cell is missing from printer.cells -- no wires, no error, and
    #- the position counter never advances, so the output is a pile of
    #- symbols at one spot that netlists without complaint. It happened
    #- here because the design holds the devices in maglib, not in
    #- design.cells; their SUBCKTS are in the cicspi registry from
    #- the netlist that placed them, and that is what the printer
    #- actually reads (instcell.ckt.nodes), so stand-ins carrying the
    #- registry subckt are the whole requirement.
    obj.cells.update(getattr(design, "cells", {}))
    referenced = set()
    for name in names:
        cellobj = design.cells.get(name)
        ckt = getattr(cellobj, "ckt", None)
        for inst in (getattr(ckt, "instances", None) or []):
            nm = getattr(inst, "subcktName", "")
            if nm:
                referenced.add(nm)
    #- and every sibling library's symbols are findable, so a device
    #- cell resolves to ITS OWN library. Without this the printer only
    #- saw symbols in the library being written, which required local
    #- COPIES of every device symbol -- 392 of them, in one repo,
    #- committed by accident -- and stamped the generated schematics
    #- with references to the copies instead of the originals.
    import glob as _glob
    for symfile in _glob.glob(os.path.join(libdir, "*", "*.sym")):
        if symfile not in obj.lib_symbols:
            obj.lib_symbols.append(symfile)
    for nm in sorted(referenced):
        if nm in obj.cells:
            continue
        sub = cicspi.Subckt.getSubckt(nm)
        if sub is None:
            log.warning(f"{nm}: no subckt in the registry; its instances "
                        f"will print without wires")
            continue
        stand_in = cic.Cell(nm)
        stand_in.ckt = sub
        #- the library the symbol actually lives in, preferring a
        #- sibling over the library being written: the reference
        #- embedded in the .sch is <libname>/<cell>.sym, and it should
        #- name the device library, not a local copy
        own = os.path.join(libdir, lib, nm + ".sym")
        for symfile in sorted(_glob.glob(os.path.join(libdir, "*",
                                                      nm + ".sym"))):
            if os.path.abspath(symfile) != os.path.abspath(own):
                stand_in.libpath = os.path.dirname(symfile)
                break
        obj.cells[nm] = stand_in
    obj.print(design)

    #- The CUT cells travel with every subcell. A route that changes
    #- layer places an InstanceCut referring to cut_<A><B>_NxM, and a
    #- .cic that does not define those cells resolves the via to
    #- nothing -- so the route checker reads the corridor as empty and
    #- says the column is free. A wrong "nothing blocks" is worse than
    #- an error, and they are a few hundred bytes each.
    from cicpy.core.cut import Cut as _Cut
    cuts = {n: c for n, c in getattr(design,"cells",{}).items()
            if isinstance(c, _Cut)}

    for name in names:
        cellobj = design.cells.get(name)
        if cellobj is None:
            continue
        cicfile = libdir + lib + os.path.sep + name + ".cic"
        one = cic.Design()
        one.cells = dict(cuts)
        one.cells[name] = cellobj
        if hasattr(one,"cellnames"):
            #- cuts first: defined before they are used
            one.cellnames = sorted(cuts) + [name]
        try:
            with open(cicfile,"w") as fo:
                fo.write(json.dumps(one.toJson(),indent=4))
        except Exception as ex:
            log.warning(f"{name}: could not write {cicfile}: {ex}")
        ports = " ".join(getattr(getattr(cellobj, "ckt", None),
                                 "nodes", None) or [])
        log.info(f"  {name}: {ports or '(no ports)'}")

    #- Say how to check them. The route tools need the device library
    #- passed in, and working that out from scratch is a papercut every
    #- single time.
    log.info(f"  check one with:  cicpy svg <libdir>/{lib}/<SUBCELL>.cic "
             f"<techfile> <SUBCELL> --I <device-library>.cic")


def _ensure_sidecar(dirname, cell):
    path = os.path.join(dirname, cell + ".py")
    if os.path.exists(path):
        return

    os.makedirs(dirname, exist_ok=True)
    with open(path, "w") as fo:
        fo.write(_empty_sidecar(cell))
    log.info(f"Created the sidecar {path}")


def _empty_sidecar(cell):
    from cicpy.sidecar import class_name
    return f'''"""{cell}: how cicpy makes the layout from the schematic."""
from cicpy.sidecar import SidecarCell


class {class_name(cell)}(SidecarCell):
    """The steps run in this order, and each has an empty method in
    SidecarCell or one that does something: call super() first.

        beforePlace   settings for the placement
        afterPlace    groups, stacks and tap cells
        beforeRoute   the routes to draw
        afterRoute    what needs the finished routes
        afterPorts    the ports
    """

    def afterPlace(self, layout):
        super().afterPlace(layout)

    def beforeRoute(self, layout):
        super().beforeRoute(layout)
'''


def _format_route_desc(short):
    routes = short.get("routes", [])
    if not routes:
        return "none"

    external = [route for route in routes if not route.get("debug_internal", False)]
    if external:
        routes = external

    primary = routes[0]
    desc = (
        f"{primary['name']}[{primary['layer']} {primary['route']} {primary['options']}]"
        + (f" cmd={primary['debug_command']}" if primary.get("debug_command") else "")
        + (f" at {primary['debug_callsite']}" if primary.get("debug_callsite") else "")
    )
    extra = len(routes) - 1
    if extra > 0:
        desc += f" (+{extra} more routes)"
    return desc


def _report_route_shorts(lcell):
    try:
        result = lcell.checkRouteShorts()
    except Exception as exc:
        log.warning(f"Route short report failed for {lcell.name}: {exc}")
        return

    shorts = result.get("shorts", [])
    log.info(
        f"Route short report for {lcell.name}: "
        f"shorts={len(shorts)} components={result.get('component_count', 0)} "
        f"shapes={result.get('shape_count', 0)}"
    )

    for short in shorts:
        bounds = short["bounds"]
        log.warning(
            f"ROUTE SHORT component={short['component']} nets={','.join(short['nets'])} "
            f"bounds=({bounds.x1},{bounds.y1})-({bounds.x2},{bounds.y2}) rects={short['rect_count']} "
            f"routes={_format_route_desc(short)}"
        )


def _report_connectivity(lcell):
    try:
        result = lcell.checkConnectivity()
    except Exception as exc:
        log.warning(f"Connectivity report failed for {lcell.name}: {exc}")
        return

    shorts = result.get("shorts", [])
    opens = result.get("opens", [])
    log.info(
        f"Connectivity report for {lcell.name}: "
        f"shorts={len(shorts)} opens={len(opens)} "
        f"components={result.get('component_count', 0)} shapes={result.get('shape_count', 0)}"
    )

    for short in shorts:
        bounds = short["bounds"]
        log.warning(
            f"SHORT component={short['component']} nets={','.join(short['nets'])} "
            f"bounds=({bounds.x1},{bounds.y1})-({bounds.x2},{bounds.y2}) rects={short['rect_count']} "
            f"routes={_format_route_desc(short)}"
        )
        for bridge in short.get("bridges", ()):
            log.warning("  " + cic.LayoutCell.describeBridge(bridge))
        for chain in short.get("chains", ()):
            log.warning("  " + cic.LayoutCell.describeChain(chain))

    for open_net in opens:
        if open_net["type"] == "split":
            log.warning(f"OPEN net={open_net['net']} split_components={open_net['components']}")
        else:
            log.warning(f"OPEN net={open_net['net']} unmatched_anchors={open_net['anchors']}")





@cli.command("stackorder")
@click.pass_context
@click.argument("spicefile")
@click.argument("cell")
@click.option("--terminal",default="D",help="Which terminal the rail would sit on")
@click.option("--group",default="",help="Only this column, e.g. n_load")
@click.option("--verbose",is_flag=True,help="List the instances too")
def stackorder(ctx,spicefile,cell,terminal,group,verbose):
    """Which columns are interleaved, and what reordering them would buy.

    A rail down a column crosses every pin it passes, so a net whose
    pins are interleaved with another's cannot have one. That is the
    device order, which placement decides. Ask before placing rather
    than reading it back out of a short.
    """
    import cicspi
    from cicpy.core import stackorder as so
    sp = cicspi.SpiceParser()
    sp.parseFile(spicefile)
    if(cell not in sp):
        log.error(f"Could not find {cell} in {spicefile}")
        raise SystemExit(2)
    rows = so.analyse(sp[cell], terminal, [group] if group else None)
    click.echo(so.report(rows, verbose))


@cli.command("checkroutes")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("cell")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
@click.option("--layer",default="",help="Only anchor nets on this layer")
def checkroutes(ctx,cicfile,techfile,cell,includes,layer):
    """Check a cell in a .cic for shorts and opens.

    The same geometric connectivity analysis the layout GUI shows and
    that spi2mag --check-connectivity runs, but reading a .cic that is
    already on disk instead of re-running placement. That makes it
    usable on a ciccreator library, where re-placing the cell would
    replace the layout being checked rather than judge it.
    """
    cic.Rules(techfile)
    design = load_design(cicfile, includes)

    if(cell not in design.cells):
        log.error(f"Could not find cell {cell} in {cicfile}")
        raise SystemExit(2)

    lcell = design.cells[cell]
    if(not hasattr(lcell,"checkConnectivity")):
        log.error(f"{cell} is a {lcell.__class__.__name__}, which carries no connectivity")
        raise SystemExit(2)

    result = lcell.checkConnectivity(layer)
    shorts = result.get("shorts",[])
    opens = result.get("opens",[])

    _report_connectivity(lcell)

    if(shorts or opens):
        raise SystemExit(1)
    log.info(f"{cell}: no shorts, no opens")


@cli.command("tracks")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("cell")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
@click.option("--layer",default="",help="Only this layer")
@click.option("--band",default="",help="Only tracks whose coordinate is in LO:HI")
@click.option("--free",default="",help="Report tracks free over the span LO:HI")
@click.option("--verbose",is_flag=True,help="List free tracks too")
def tracks(ctx,cicfile,techfile,cell,includes,layer,band,free,verbose):
    """Report which routing tracks are occupied, and by what.

    A route is placed with a track number that is an offset from the
    net's own pins, so two nets in the same column land on each other at
    the same number and neither can tell. Finding that out by drawing it
    and reading the short report costs a regeneration per guess. This
    answers the question directly: which corridor is free, and where.
    """
    cic.Rules(techfile)
    design = load_design(cicfile, includes)
    if(cell not in design.cells):
        log.error(f"Could not find cell {cell} in {cicfile}")
        raise SystemExit(2)

    from cicpy.core.trackmap import TrackMap
    tm = TrackMap(design.cells[cell]).build()

    b = None
    if(band):
        lo,hi = band.split(":")
        b = (float(lo), float(hi))

    if(free):
        lo,hi = free.split(":")
        for lname in sorted(tm.tracks):
            if(layer and lname != layer):
                continue
            idx = tm.free_between(lname, float(lo), float(hi),
                                  b[0] if b else None, b[1] if b else None)
            coords = [int(tm.tracks[lname][i].coord) for i in idx]
            console.print(f"{lname}: {len(idx)} tracks free over {lo}..{hi}")
            console.print("   " + ", ".join(f"t{i}@{c}" for i,c in zip(idx,coords)))
        return

    console.print(tm.report(layer=layer or None, band=b, verbose=verbose))


@cli.command("blockers")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("cell")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
@click.option("--net",required=True,help="The net that wants to route here")
@click.option("--box",required=True,help="X1:X2:Y1:Y2, the via column to test")
def blockers(ctx,cicfile,techfile,cell,includes,net,box):
    """What stops NET from dropping a via column in BOX.

    A wire of another net is space to route around; a PIN of another net
    is space that cannot be crossed at all. And the collision is rarely
    on one layer: a trunk on M4 and a pin on M1 never share a track, so
    a same-layer check reports nothing. What collides is the via column
    -- a route reaching a pin comes down through every layer at that x,
    and any other net's pin in the way is shorted.

    This asks that question directly, before anything is drawn.
    """
    cic.Rules(techfile)
    design = load_design(cicfile, includes)
    if(cell not in design.cells):
        log.error(f"Could not find cell {cell} in {cicfile}")
        raise SystemExit(2)
    from cicpy.core.trackmap import TrackMap
    tm = TrackMap(design.cells[cell], block_pins=True).build()
    try:
        x1,x2,y1,y2 = [float(v) for v in box.split(":")]
    except ValueError:
        log.error("--box wants X1:X2:Y1:Y2")
        raise SystemExit(2)
    hits = tm.column_blockers(net, x1, x2, y1, y2)
    if not hits:
        console.print(f"{net}: nothing blocks the column {box}")
        return
    seen = set()
    console.print(f"{net}: {len(hits)} blocking pin spans in {box}")
    for other, coord, s0, s1 in hits:
        key = (other, coord, s0, s1)
        if key in seen:
            continue
        seen.add(key)
        console.print(f"   {other:16s} at {coord}  span {s0}..{s1}")


@cli.command("findroute")
@click.pass_context
@click.argument("cicfile")
@click.argument("techfile")
@click.argument("cell")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
@click.option("--net",required=True,help="Net to route")
@click.option("--start",required=True,help="X,Y,LAYER")
@click.option("--stop",required=True,help="X,Y,LAYER")
def findroute(ctx,cicfile,techfile,cell,includes,net,start,stop):
    """Search a path for NET, and report it without drawing anything.

    The search knows what is in the way, including other nets' PINS,
    which the route.py router does not model at all. It draws nothing:
    the point is to be able to ask "is there a way through, and what
    does it cost" before committing geometry.

    A failure is a diagnosis, not a shrug -- it reports how far the
    search got and what was blocking.
    """
    cic.Rules(techfile)
    design = load_design(cicfile, includes)
    if(cell not in design.cells):
        log.error(f"Could not find cell {cell} in {cicfile}")
        raise SystemExit(2)
    from cicpy.core.trackmap import TrackMap
    from cicpy.core.mazerouter import MazeRouter, Blocked

    def _node(text):
        parts = text.split(",")
        if len(parts) != 3:
            log.error("--start/--stop want X,Y,LAYER")
            raise SystemExit(2)
        return (int(float(parts[0])), int(float(parts[1])), parts[2].strip())

    tm = TrackMap(design.cells[cell], block_pins=True).build()
    r = MazeRouter(tm, net)
    a, b = _node(start), _node(stop)
    try:
        path = r.search(a, b, r.manhattan_heuristic(r.snap(b)))
    except Blocked as e:
        console.print(f"{net}: BLOCKED")
        console.print(f"   {e}")
        console.print(f"   nodes explored: {e.reached}")
        for other, coord, s0, s1 in e.blockers[:10]:
            console.print(f"   blocker {other} at {coord} span {s0}..{s1}")
        raise SystemExit(1)
    runs, vias = r.segments(path)
    console.print(f"{net}: path found, {len(path)} nodes -> {len(runs)} runs, {len(vias)} vias")
    for layer,x1,y1,x2,y2 in runs:
        console.print(f"   run {layer:3s} {x1},{y1} -> {x2},{y2}")
    for la,lb,x,y in vias:
        ok = "ok" if r.via_is_free(x,y) else "BLOCKED"
        console.print(f"   via {la}->{lb} at {x},{y}  [{ok}]")


@cli.command("gui")
@click.pass_context
@click.argument("cicfile")
@click.option("--tech","techfile",default=None,help="Tech file (.tech). Auto-discovered from <ipdir>/tech/cic/*.tech if omitted.")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
@click.option("--no-auto-libs",is_flag=True,help="Disable auto-discovery of dependency libraries via the IP's config.yaml.")
@click.option("--rerun-cmd",default=None,help="Shell command to rerun spi2mag (Ctrl+R / auto on .py change). Default: 'make' in IP root.")
@click.option("--rerun-cwd",default=None,help="Working directory for --rerun-cmd. Default: IP root (dir with config.yaml).")
def gui(ctx,cicfile,techfile,includes,no_auto_libs,rerun_cmd,rerun_cwd):
    """Open a Qt viewer on a .cic file (PySide6 required: pip install 'cicpy[gui]')."""
    from cicpy.gui.app import run
    run(cicfile, techfile=techfile, includes=includes, auto_libs=not no_auto_libs,
        rerun_cmd=rerun_cmd, rerun_cwd=rerun_cwd)


@cli.command("orc")
@click.pass_context
@click.argument("orcfile")
def orc(ctx,orcfile):
    """[Deprecated] Orchestrate cic"""
    orc = cic.OrcFile(orcfile)
    orc.run()


@cli.command("filter")
@click.pass_context
@click.argument("cicfile")
@click.argument("cell")
@click.option("--I","includes",multiple=True,help="Additional .cic library file or glob to merge before processing")
def filter(ctx,cicfile,cell,includes):
    """[Deprecated] Parse a .cic file and optional included libraries"""
    load_design(cicfile, includes)


if __name__ == '__main__':
    cli(obj={})


@cli.command("compile")
@click.pass_context
@click.argument("objectfile")
@click.argument("techfile")
@click.argument("library", required=False, default="")
@click.option("--I", "includes", multiple=True, help="Path to search for include files")
@click.option("--prefix", default="", help="Prefix for every cell name")
@click.option("--keep-going", is_flag=True, help="Continue past cells this port cannot build yet")
@click.option("--layskill",is_flag=True,help="Also write Skill Layout file")
@click.option("--schskill",is_flag=True,help="Also write Skill Schematic file")
@click.option("--verilog",is_flag=True,help="Also write verilog file [EXPERIMENTAL]")
@click.option("--spice",is_flag=True,help="Also write spice file")
@click.option("--xschem",is_flag=True,help="Also write xschem schematics")
@click.option("--magic",is_flag=True,help="Also write magic layout")
@click.option("--smash",default=None,help="List of transistors to smash schematic hierarchy")
@click.option("--exclude",default="",help="Regex of cells to ignore")
def compile_(ctx, objectfile, techfile, library, includes, prefix, keep_going,
             layskill, schskill, verilog, spice, xschem, magic, smash, exclude):
    """Compile a ciccreator object definition (.json) into a .cic file.

    This is the job `bin/cic` does in ciccreator: read an object file,
    its companion .spi netlist and a technology file, run the place /
    route / paint lifecycle over every cell, and write the result.

    The transpile outputs (--spice, --xschem, --magic, ...) run on the
    compiled design directly, so `compile --spice --magic` replaces a
    compile followed by a transpile without the .cic reload between.
    """
    from .compiler import Compiler

    if not library:
        library = re.sub(r"\.json$", "", os.path.basename(objectfile))

    rules = cic.Rules(techfile)
    design = cic.Design()
    design.libname = library

    comp = Compiler(design, includePaths=includes, prefix=prefix, keepGoing=keep_going)
    comp.read(objectfile)
    if comp.failed:
        log.warning(f"{len(comp.failed)} cell(s) not built: "
                    + ", ".join(n for n, _ in comp.failed))

    obj = comp.toJson()
    obj["info"] = {
        "file": objectfile,
        "rules": techfile,
        "library": library,
        "arguments": " ".join(sys.argv),
    }
    out = library + ".cic"
    with open(out, "w") as fo:
        json.dump(obj, fo, indent=1, sort_keys=True)
    log.info(f"Writing {out}")

    #- the transpile stage, straight from memory -- no reload of the
    #- .cic that was just written
    if any((layskill, schskill, verilog, spice, xschem, magic)):
        if comp.prefix:
            #- the prefix lands on names at write time, never during
            #- the build (and the object file can set one itself), so
            #- prefixed output must come off the file
            design = load_design(out)
        else:
            #- print exactly what the .cic carries: toJson drops the
            #- unused cells when topcells is set, and an internal
            #- pattern cell the file never sees must not be printed
            kept = {c.get("name") for c in obj.get("cells", [])}
            design.cellnames = [n for n in design.cellnames if n in kept]
        _run_printers(design, rules, library,
                      layskill=layskill, schskill=schskill, verilog=verilog,
                      spice=spice, xschem=xschem, magic=magic,
                      smash=smash, exclude=exclude)
