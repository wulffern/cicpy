"""A sidecar is a class. One of plain functions is refused, unless
--classic is given, and the refusal touches nothing."""
import os
import sys
import tempfile
import unittest

OLD = """def afterPlace(layout):
    pass

data = {}
"""
EMPTY = "# def afterPlace(layout):\n#     pass\n"


class Classic(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.lib = os.path.join(self.dir.name, "LIB")
        os.mkdir(self.lib)
        self.path = list(sys.path)

    def tearDown(self):
        from cicpy import sidecar
        sidecar.allow_classic = False
        sys.path[:] = self.path
        self.dir.cleanup()

    def _write(self, name, text):
        with open(os.path.join(self.lib, name), "w") as f:
            f.write(text)

    def _run(self, cell, *args):
        from click.testing import CliRunner
        from cicpy.cic import cli
        return CliRunner().invoke(
            cli, ["spi2mag", "none.spi", "LIB", cell, "--libdir",
                  self.dir.name + "/", *args])

    def test_functions_are_refused_and_nothing_is_touched(self):
        self._write("CLASSIC_A.py", OLD)
        self._write("CLASSIC_A.mag", "magic")
        r = self._run("CLASSIC_A")
        self.assertEqual(r.exit_code, 1)
        self.assertIn("class CLASSIC_A(SidecarCell)", r.output)
        self.assertIn("--classic", r.output)
        self.assertTrue(os.path.exists(os.path.join(self.lib, "CLASSIC_A.mag")))

    def test_the_switch_lets_them_through(self):
        from cicpy import sidecar
        self._write("CLASSIC_B.py", OLD)
        r = self._run("CLASSIC_B", "--classic")
        self.assertNotIn("plain functions", r.output)
        self.assertTrue(sidecar.allow_classic)

    def test_the_old_empty_template_is_no_sidecar_of_functions(self):
        from cicpy import sidecar
        self._write("CLASSIC_C.py", EMPTY)
        self.assertIsNone(sidecar.load_sidecar_class(self.lib, "CLASSIC_C"))

    def test_the_empty_sidecar_is_a_class(self):
        from cicpy import sidecar
        from cicpy.cic import _ensure_sidecar
        for cell in ("CLASSIC_D", "7SEG-X"):
            _ensure_sidecar(self.lib, cell)
            cls = sidecar.load_sidecar_class(self.lib, cell)
            self.assertTrue(issubclass(cls, sidecar.SidecarCell))

    def test_paths_of_a_stack_can_be_a_property(self):
        from cicpy.sidecar import SidecarCell, Stack

        class TOP(SidecarCell):
            class a(Stack):
                match = "^xa"

                @property
                def paths(self):
                    return [dict(net=self.__name__)]
        self.assertEqual(TOP.compile()["subcells"][0]["paths"],
                         [{"net": "a"}])


if __name__ == "__main__":
    unittest.main()
