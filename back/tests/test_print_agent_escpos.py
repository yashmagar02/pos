"""Receipt plain_text helpers + ESC/POS CR+LF (agent script when mounted)."""

from __future__ import annotations

import importlib.util
import os
import unittest
from pathlib import Path

HINDI = "\u0928\u092e\u0938\u094d\u0924\u0947\n\u0927\u0928\u094d\u092f\u0935\u093e\u0926\n"
MARATHI = "\u0915\u0943\u092a\u092f\u093e \u092a\u094d\u0930\u0924\u0940\u0915\u094d\u0937\u093e \u0915\u0930\u093e\n"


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


def _host_any_font() -> str | None:
    for path in (
        r"C:\Windows\Fonts\Nirmala.ttc",
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    ):
        if Path(path).is_file():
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

    def _caps(self, **overrides):
        caps = {
            "pillow_available": True,
            "raqm_available": True,
            "font_available": True,
            "devanagari_font_available": True,
        }
        caps.update(overrides)
        return caps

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

    def test_report_exposes_shaping_capabilities(self):
        report = self.mod.build_printer_report(dry_run=True)
        for key in (
            "raqm_available",
            "raster_available",
            "font_available",
            "devanagari_font_available",
            "raster_mode",
        ):
            self.assertIn(key, report)
        self.assertIsInstance(report["raqm_available"], bool)
        self.assertIsInstance(report["raster_available"], bool)
        self.assertIsInstance(report["font_available"], bool)
        self.assertIsInstance(report["devanagari_font_available"], bool)

    def test_devanagari_selects_raster_and_ascii_does_not(self):
        os.environ["PRINT_AGENT_RASTER"] = "auto"
        ascii_payload = {"plain_text": "RECEIPT\nOrder #1\n", "paper_columns": 32}
        self.assertFalse(self.mod._needs_raster(ascii_payload))
        self.assertTrue(self.mod._needs_raster({"plain_text": HINDI, "paper_columns": 32}))
        self.assertTrue(self.mod._needs_raster({"plain_text": MARATHI, "paper_columns": 32}))
        os.environ["PRINT_AGENT_RASTER"] = "off"
        self.assertFalse(self.mod._needs_raster({"plain_text": HINDI, "paper_columns": 32}))
        os.environ.pop("PRINT_AGENT_RASTER", None)

    def test_plain_protocol_never_rasters(self):
        self.assertFalse(
            self.mod._needs_raster({"print_protocol": "plain", "plain_text": HINDI})
        )

    def test_ascii_escpos_has_no_raster_commands(self):
        os.environ["PRINT_AGENT_RASTER"] = "auto"
        try:
            data = self.mod.render_job_escpos(
                {"plain_text": "RECEIPT\nOrder #1\n", "paper_columns": 32}
            )
        finally:
            os.environ.pop("PRINT_AGENT_RASTER", None)
        self.assertNotIn(b"\x1dv0\x00", data)
        self.assertIn(b"RECEIPT\r\n", data)

    def test_check_raster_support_raqm_available(self):
        # Hindi is fine only when shaping support is actually present.
        self.mod.check_raster_support(HINDI, self._caps())

    def test_check_raster_support_raqm_missing(self):
        with self.assertRaises(self.mod.RasterUnsupported) as ctx:
            self.mod.check_raster_support(HINDI, self._caps(raqm_available=False))
        self.assertIn("libraqm", str(ctx.exception))
        self.assertIn("NOT printed", str(ctx.exception))

    def test_check_raster_support_missing_devanagari_font(self):
        with self.assertRaises(self.mod.RasterUnsupported) as ctx:
            self.mod.check_raster_support(
                MARATHI, self._caps(devanagari_font_available=False)
            )
        self.assertIn("Devanagari", str(ctx.exception))

    def test_check_raster_support_needs_any_font_for_ascii(self):
        with self.assertRaises(self.mod.RasterUnsupported) as ctx:
            self.mod.check_raster_support(
                "RECEIPT\n", self._caps(font_available=False)
            )
        self.assertIn("TrueType", str(ctx.exception))

    def test_hindi_raster_fails_without_raqm_on_this_host(self):
        caps = self.mod._raster_capabilities()
        if caps["raqm_available"]:
            self.skipTest("host Pillow has RAQM; missing-raqm path not testable here")
        with self.assertRaises(self.mod.RasterUnsupported) as ctx:
            self.mod.render_payload_raster(
                {"plain_text": HINDI, "paper_columns": 32}
            )
        self.assertIn("libraqm", str(ctx.exception))

    def test_explicit_non_devanagari_font_is_rejected(self):
        font = _host_any_font()
        if not font:
            self.skipTest("no host font")
        family = self.mod._font_family(font)
        if any(marker in family for marker in self.mod._DEVANAGARI_FAMILIES):
            self.skipTest("host font is Devanagari-capable")
        os.environ["PRINT_AGENT_FONT_PATH"] = font
        try:
            self.assertIsNone(self.mod._devanagari_font_path())
        finally:
            os.environ.pop("PRINT_AGENT_FONT_PATH", None)

    @unittest.skipUnless(
        importlib.util.find_spec("PIL") is not None,
        "Pillow not installed on this host",
    )
    def test_ascii_raster_render_frames_gs_v0(self):
        font = _host_any_font()
        if not font:
            self.skipTest("no TrueType font on this host")
        data = self.mod.render_payload_raster(
            {"plain_text": "RECEIPT TEST\n", "paper_columns": 32},
            capabilities={
                "pillow_available": True,
                "raqm_available": False,
                "font_available": True,
                "font_path": font,
                "devanagari_font_available": False,
                "devanagari_font_path": "",
            },
        )
        self.assertIn(b"\x1dv0\x00", data)
        self.assertTrue(data.startswith(b"\x1b@"))
        self.assertTrue(data.endswith(b"\x1dV\x00"))


if __name__ == "__main__":
    unittest.main()
