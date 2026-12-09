"""Receipt plain_text helpers + ESC/POS CR+LF (agent script when mounted)."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


def _print_agent_path() -> Path | None:
    """Repo `scripts/print-agent/print_agent.py` when the whole repo is visible."""
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "scripts" / "print-agent" / "print_agent.py",
        Path("/app/../scripts/print-agent/print_agent.py").resolve(),
        Path("/development/pos/scripts/print-agent/print_agent.py"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


class TestReceiptPad(unittest.TestCase):
    def test_pad_columns(self):
        from app.print_service import _pad_columns

        line = _pad_columns("2x Burger", "12.50", width=32)
        self.assertEqual(len(line), 32)
        self.assertTrue(line.startswith("2x Burger"))
        self.assertTrue(line.endswith("12.50"))


@unittest.skipUnless(_print_agent_path() is not None, "print_agent.py not mounted in this environment")
class TestRenderEscpos(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        path = _print_agent_path()
        assert path is not None
        spec = importlib.util.spec_from_file_location("print_agent_under_test", path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.mod = mod

    def test_uses_crlf_not_bare_lf(self):
        data = self.mod.render_escpos("RECEIPT\nOrder #1\nTable: T01\n")
        self.assertIn(b"Order #1\r\n", data)
        self.assertIn(b"Table: T01\r\n", data)
        self.assertNotIn(b"Order #1\nTable", data)

    def test_title_gets_center_and_size_commands(self):
        data = self.mod.render_escpos("RECEIPT\nOrder #1\n")
        self.assertTrue(data.startswith(b"\x1b@"))
        self.assertIn(b"\x1ba\x01", data)
        self.assertIn(b"\x1b!\x30", data)
        self.assertIn(b"RECEIPT\r\n", data)
        self.assertIn(b"\x1ba\x00", data)

    def test_probe_printer_reachable(self):
        import socket

        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        host, port = server.getsockname()
        try:
            ok, error = self.mod.probe_printer_reachable(host, port, max_age=0)
            self.assertTrue(ok, error)
        finally:
            server.close()

        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        dead_port = closed.getsockname()[1]
        closed.close()
        ok, error = self.mod.probe_printer_reachable(host, dead_port, max_age=0)
        self.assertFalse(ok)
        self.assertTrue(error)

    def test_dry_run_report_has_unknown_reachability(self):
        report = self.mod.build_printer_report(dry_run=True)
        self.assertTrue(report["dry_run"])
        for row in report["printers"]:
            self.assertIsNone(row["reachable"])
            self.assertEqual(row["error"], "")

    def test_devanagari_selects_raster_and_ascii_does_not(self):
        import os

        os.environ["PRINT_AGENT_RASTER"] = "auto"
        ascii_payload = {"plain_text": "RECEIPT\nOrder #1\n", "paper_columns": 32}
        hindi_payload = {"plain_text": "नमस्ते\nधन्यवाद\n", "paper_columns": 32}
        marathi_payload = {"plain_text": "कृपया प्रतीक्षा करा\n", "paper_columns": 32}
        self.assertFalse(self.mod._needs_raster(ascii_payload))
        self.assertTrue(self.mod._needs_raster(hindi_payload))
        self.assertTrue(self.mod._needs_raster(marathi_payload))
        os.environ["PRINT_AGENT_RASTER"] = "off"
        self.assertFalse(self.mod._needs_raster(hindi_payload))

    def test_plain_protocol_never_rasters(self):
        self.assertFalse(self.mod._needs_raster({"print_protocol": "plain", "plain_text": "नमस्ते"}))

    @unittest.skipUnless(
        importlib.util.find_spec("PIL") is not None,
        "Pillow not installed on this host",
    )
    def test_raster_render_frames_gs_v0(self):
        if not self.mod._font_path():
            self.skipTest("no TrueType font on this host")
        data = self.mod.render_payload_raster(
            {"title": "RECEIPT", "plain_text": "नमस्ते\n", "paper_columns": 32}
        )
        self.assertIn(b"\x1dv0\x00", data)
        self.assertTrue(data.startswith(b"\x1b@"))
        self.assertTrue(data.endswith(b"\x1dV\x00"))


if __name__ == "__main__":
    unittest.main()
