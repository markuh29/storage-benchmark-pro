"""Alle vier Tests mit kleinen Mengen:  python3 -m unittest discover tests"""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import program  # noqa: E402

BLOCKS = 12


class Drive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = temp.name
        # Rechner in der Prüfung haben wenig Platz, die Reserve der Systemplatte ist hier egal
        original = program.on_system_disk
        program.on_system_disk = lambda path: False
        self.addCleanup(setattr, program, "on_system_disk", original)

    def run_test(self, test, app=None):
        app = app or program.Benchmark()
        app.start(self.path, test, BLOCKS * program.BLOCK / program.GB + 0.06, False, 40, 0.05)
        while app.phase != "idle":
            time.sleep(0.02)
        self.assertIsNone(app.error)
        self.assertTrue(app.done)
        self.assertEqual(os.listdir(self.path), [], "Testdateien blieben liegen")
        return app

    def test_all_modes(self):
        for test in program.TESTS:
            with self.subTest(test):
                app = self.run_test(test)
                self.assertGreater(app.written, 0)
                self.assertEqual(app.bad, 0)
                self.assertEqual(app.checked, app.written if test in ("read", "real") else 0)
                app.snapshot()

    def test_finds_damaged_data(self):
        class Fake(program.Benchmark):
            def read(self, pattern, parts):
                with open(os.path.join(self.folder, parts[0][0]), "r+b") as file:
                    file.seek(3 * program.BLOCK + 700)
                    byte = file.read(1)
                    file.seek(3 * program.BLOCK + 700)
                    file.write(bytes([byte[0] ^ 1]))
                super().read(pattern, parts)

        self.assertEqual(self.run_test("real", Fake()).bad, program.SECTOR)

    @unittest.skipUnless(program.SYSTEM == "Windows", "nur Windows")
    def test_windows_reads_past_the_cache(self):
        path = os.path.join(self.path, "a.bin")
        Path(path).write_bytes(bytes(8192))
        fd = program.open_unbuffered(path)
        try:
            # Ohne Zwischenspeicher lehnt Windows Mengen ab, die nicht auf Sektoren aufgehen
            with self.assertRaises(OSError):
                os.read(fd, 100)
        finally:
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
