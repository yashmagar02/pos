#!/usr/bin/env python3
"""
LAN print agent for Satisfecho POS (#317).

Polls the cloud backend for pending print jobs and sends ESC/POS text to a
network thermal printer (JetDirect :9100) or writes to a dry-run file.

Environment:
  PRINT_AGENT_API_BASE   Base URL including /api if behind HAProxy
                         (e.g. http://127.0.0.1:4202/api or https://satisfecho.de/api)
  PRINT_AGENT_TOKEN      Agent token from Settings → Printing (shown once at create)
  PRINT_AGENT_POLL_SEC   Poll interval seconds (default 2)
  KITCHEN_PRINTER_HOST   Host/IP for kitchen role (default 127.0.0.1)
  KITCHEN_PRINTER_PORT   Port (default 9100)
  BAR_PRINTER_HOST       Host/IP for bar role (default same as kitchen)
  BAR_PRINTER_PORT       Port (default kitchen/receipt port)
  RECEIPT_PRINTER_HOST   Host/IP for receipt role (default same as kitchen)
  RECEIPT_PRINTER_PORT   Port (default 9100)
  PRINT_AGENT_DRY_RUN    If 1/true, write bytes to PRINT_AGENT_DRY_RUN_DIR instead of TCP
  PRINT_AGENT_DRY_RUN_DIR Output directory for dry-run files (default repo tmp/)
  PRINT_AGENT_PROBE      If 1/true, send Epson GS I model inquiry on TCP :9100
                         (OFF by default — many printers print garbage / blank pages)
  PRINT_AGENT_PROTOCOL   Override: escpos (thermal) or plain (office/HP). Job payload
                         print_protocol from Settings wins when set.
  PRINT_AGENT_RASTER     auto (default): rasterize text that ESC/POS cp437 cannot
                         encode (Hindi/Marathi). off: never rasterize. force: always.
                         Hindi/Marathi requires Pillow with libraqm; without it the
                         job fails instead of printing unshaped text.
  PRINT_AGENT_FONT_PATH  TrueType font for raster mode. Must be a Devanagari-capable
                         font for Hindi/Marathi. The container ships Noto Sans
                         Devanagari.

Usage (from repo root):
  export PRINT_AGENT_API_BASE=http://127.0.0.1:4202/api
  export PRINT_AGENT_TOKEN=YOUR_TOKEN_HERE
  export PRINT_AGENT_DRY_RUN=1
  python3 scripts/print-agent/print_agent.py

Docs: docs/0070-hardware-printing.md
  https://github.com/satisfecho/pos/blob/master/docs/0070-hardware-printing.md
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ESC = b"\x1b"
GS = b"\x1d"

# Keep in sync with back/app/print_agent_version.py EXPECTED_PRINT_AGENT_VERSION.
AGENT_VERSION = "1.5.0"

DOCS_URL = (
    "https://github.com/satisfecho/pos/blob/development/docs/0070-hardware-printing.md"
)
DOCS_LOCAL = "docs/0070-hardware-printing.md"
UPDATE_URL = (
    "https://github.com/satisfecho/pos/blob/development/scripts/print-agent/print_agent.py"
)


def _script_sha256() -> str:
    try:
        data = Path(__file__).resolve().read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(data).hexdigest()[:16]


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _print_usage(*, missing_token: bool = False) -> None:
    """Help text for -h/--help and when PRINT_AGENT_TOKEN is missing."""
    if missing_token:
        print("PRINT_AGENT_TOKEN is required.", file=sys.stderr)
        print(file=sys.stderr)
    print(
        "Satisfecho LAN print agent. Set PRINT_AGENT_TOKEN from Settings → Printing\n"
        "(token is shown once when you create the agent).\n"
        "\n"
        "Linux / macOS (bash/zsh), from the repo root:\n"
        "  export PRINT_AGENT_API_BASE=http://127.0.0.1:4202/api\n"
        "  export PRINT_AGENT_TOKEN=YOUR_TOKEN_HERE\n"
        "  export PRINT_AGENT_DRY_RUN=1\n"
        "  python3 scripts/print-agent/print_agent.py\n"
        "\n"
        "Or one line:\n"
        "  PRINT_AGENT_TOKEN=YOUR_TOKEN_HERE PRINT_AGENT_DRY_RUN=1 \\\n"
        "    python3 scripts/print-agent/print_agent.py\n"
        "\n"
        "Windows PowerShell:\n"
        "  $env:PRINT_AGENT_API_BASE = 'http://127.0.0.1:4202/api'\n"
        "  $env:PRINT_AGENT_TOKEN = 'YOUR_TOKEN_HERE'\n"
        "  $env:PRINT_AGENT_DRY_RUN = '1'\n"
        "  python scripts\\print-agent\\print_agent.py\n"
        "\n"
        "Windows cmd.exe:\n"
        "  set PRINT_AGENT_API_BASE=http://127.0.0.1:4202/api\n"
        "  set PRINT_AGENT_TOKEN=YOUR_TOKEN_HERE\n"
        "  set PRINT_AGENT_DRY_RUN=1\n"
        "  python scripts\\print-agent\\print_agent.py\n"
        "\n"
        f"Docs: {DOCS_LOCAL}\n"
        f"      {DOCS_URL}",
        file=sys.stderr if missing_token else sys.stdout,
    )


def _truthy(val: str) -> bool:
    return val.lower() in ("1", "true", "yes", "on")


def _api_base() -> str:
    base = _env("PRINT_AGENT_API_BASE", "http://127.0.0.1:4202/api").rstrip("/")
    return base


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "satisfecho-print-agent/1.0",
    }


def _request(method: str, url: str, token: str, body: dict | None = None) -> object:
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=_headers(token), method=method)
    try:
        # Use custom SSL context for HTTPS with local CA
        context = None
        if url.startswith("https://"):
            cafile = os.environ.get("SSL_CERT_FILE")
            if cafile and Path(cafile).is_file():
                context = ssl.create_default_context(cafile=cafile)
        with urllib.request.urlopen(req, timeout=30, context=context) as resp:
            raw = resp.read().decode("utf-8")
            if not raw:
                return None
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} {url}: {detail}") from e


WIDTH = 32  # default 58 mm; jobs may set paper_columns / paper_mm


def _width_from_payload(payload: dict | None) -> int:
    if not isinstance(payload, dict):
        return WIDTH
    cols = payload.get("paper_columns")
    try:
        c = int(cols) if cols is not None else 0
    except (TypeError, ValueError):
        c = 0
    if c in (32, 42, 48):
        return c
    mm = payload.get("paper_mm")
    try:
        m = int(mm) if mm is not None else 0
    except (TypeError, ValueError):
        m = 0
    if m == 80:
        return 48
    return WIDTH


def _cp437(text: str) -> bytes:
    return (text or "").encode("cp437", errors="replace")


def _pad_columns(left: str, right: str, width: int = WIDTH) -> str:
    left = (left or "").replace("\n", " ").strip()
    right = (right or "").strip()
    if len(left) + len(right) + 1 > width:
        left = left[: max(0, width - len(right) - 1)]
    space = width - len(left) - len(right)
    if space < 1:
        return (left + " " + right)[:width]
    return left + (" " * space) + right


def _fmt_money(cents: int) -> str:
    return f"{(cents or 0) / 100:.2f}"


def _escpos_init(out: bytearray) -> None:
    out.extend(ESC + b"@")


def _escpos_align(out: bytearray, mode: str) -> None:
    # 0 left, 1 center, 2 right
    code = {"left": 0, "center": 1, "right": 2}.get(mode, 0)
    out.extend(ESC + b"a" + bytes([code]))


def _escpos_emphasis(out: bytearray, on: bool) -> None:
    out.extend(ESC + b"E" + (b"\x01" if on else b"\x00"))


def _escpos_size(out: bytearray, *, double: bool) -> None:
    # bit0-3 height, bit4-7 width; 0x30 = double width+height
    out.extend(ESC + b"!" + (b"\x30" if double else b"\x00"))


def _escpos_line(out: bytearray, text: str) -> None:
    out.extend(_cp437(text))
    out.extend(b"\r\n")


def _escpos_cut(out: bytearray) -> None:
    out.extend(b"\r\n\r\n\r\n")
    out.extend(GS + b"V\x00")


def _protocol_from_payload(payload: dict | None) -> str:
    """escpos (thermal) or plain (office printers). Env fallback PRINT_AGENT_PROTOCOL."""
    if isinstance(payload, dict):
        raw = str(payload.get("print_protocol") or "").strip().lower()
        if raw in ("escpos", "plain"):
            return raw
    env = _env("PRINT_AGENT_PROTOCOL", "escpos").lower()
    return env if env in ("escpos", "plain") else "escpos"


def _raster_mode() -> str:
    mode = _env("PRINT_AGENT_RASTER", "auto").lower()
    return mode if mode in ("auto", "off", "force") else "auto"


def _non_cp437(text: str) -> bool:
    try:
        (text or "").encode("cp437")
        return False
    except UnicodeEncodeError:
        return True


class RasterUnsupported(RuntimeError):
    """Raster rendering is required but this agent cannot render it safely."""


# Fonts known to carry Devanagari glyphs. The container installs the first one.
_DEVANAGARI_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansDevanagari/NotoSansDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSerifDevanagari-Regular.ttf",
    "/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf",
    "/usr/share/fonts/truetype/mangal/Mangal.ttf",
)
_ANY_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
) + _DEVANAGARI_FONT_CANDIDATES
# Family names (lowercase) that we accept as Devanagari-capable when an explicit
# PRINT_AGENT_FONT_PATH is set (Pillow has no public glyph-coverage API).
_DEVANAGARI_FAMILIES = (
    "devanagari",
    "nirmala ui",
    "mangal",
    "sahadeva",
    "gargi",
    "kalimati",
)


def _font_family(path: str) -> str:
    try:
        from PIL import ImageFont

        family, _style = ImageFont.truetype(path, 12).getname()
        return (family or "").strip().lower()
    except Exception:
        return ""


def _devanagari_font_path() -> str | None:
    """Only fonts we can justify as Devanagari-capable; no silent fallback."""
    explicit = _env("PRINT_AGENT_FONT_PATH")
    if explicit and Path(explicit).is_file():
        family = _font_family(explicit)
        if any(marker in family for marker in _DEVANAGARI_FAMILIES):
            return explicit
        return None
    for path in _DEVANAGARI_FONT_CANDIDATES:
        if Path(path).is_file():
            return path
    return None


def _any_font_path() -> str | None:
    explicit = _env("PRINT_AGENT_FONT_PATH")
    candidates = (explicit,) + _ANY_FONT_CANDIDATES if explicit else _ANY_FONT_CANDIDATES
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return None


def _raster_capabilities() -> dict:
    """What this agent can actually render; reported in every heartbeat."""
    pillow_available = importlib.util.find_spec("PIL") is not None
    pillow_version = ""
    raqm_available = False
    if pillow_available:
        try:
            import PIL
            from PIL import features

            pillow_version = getattr(PIL, "__version__", "")
            raqm_available = bool(features.check("raqm"))
        except Exception:
            raqm_available = False
    font_path = _any_font_path() if pillow_available else None
    devanagari_font_path = _devanagari_font_path() if pillow_available else None
    return {
        "pillow_available": pillow_available,
        "pillow_version": pillow_version,
        "raqm_available": raqm_available,
        "font_available": bool(font_path),
        "font_path": font_path or "",
        "devanagari_font_available": bool(devanagari_font_path),
        "devanagari_font_path": devanagari_font_path or "",
        "raster_available": bool(pillow_available and font_path),
    }


def check_raster_support(text: str, capabilities: dict) -> None:
    """Fail loudly when raster is required but shaping/font support is missing."""
    if not capabilities.get("pillow_available"):
        raise RasterUnsupported(
            "Raster printing needs Pillow in the print-agent image. "
            "Rebuild the agent image, or set PRINT_AGENT_RASTER=off. Ticket NOT printed."
        )
    if _non_cp437(text):
        if not capabilities.get("raqm_available"):
            raise RasterUnsupported(
                "Hindi/Marathi text needs Pillow with libraqm (RAQM) shaping and this "
                "agent has none. Rebuild the print-agent image with libraqm, or set "
                "PRINT_AGENT_RASTER=off. Ticket NOT printed."
            )
        if not capabilities.get("devanagari_font_available"):
            raise RasterUnsupported(
                "No Devanagari TrueType font found. Install fonts-noto-core in the "
                "print-agent image or set PRINT_AGENT_FONT_PATH to a Devanagari font. "
                "Ticket NOT printed."
            )
    elif not capabilities.get("font_available"):
        raise RasterUnsupported(
            "Raster printing needs a TrueType font. Set PRINT_AGENT_FONT_PATH or use "
            "PRINT_AGENT_RASTER=off. Ticket NOT printed."
        )


def _load_raster_font(path: str, size: int, *, shaping: bool):
    """Load a font for raster. When shaping is required, never fall back to BASIC."""
    from PIL import ImageFont

    if not shaping:
        return ImageFont.truetype(path, size)
    layout = getattr(getattr(ImageFont, "Layout", None), "RAQM", None)
    if layout is None:
        raise RasterUnsupported(
            "Pillow has no RAQM layout engine for Devanagari shaping. "
            "Rebuild the print-agent image with libraqm. Ticket NOT printed."
        )
    try:
        return ImageFont.truetype(path, size, layout_engine=layout)
    except Exception as exc:
        raise RasterUnsupported(
            f"Pillow could not initialise RAQM shaping ({exc}). "
            "Rebuild the print-agent image with libraqm. Ticket NOT printed."
        ) from exc


def _wrap_for_font(line: str, font, max_px: int) -> list[str]:
    if not line:
        return [""]
    out: list[str] = []
    current = ""
    for char in line:
        if current and font.getlength(current + char) > max_px:
            out.append(current)
            current = char
        else:
            current += char
    out.append(current)
    return out


def _payload_text_blob(payload: dict) -> str:
    parts = [str(payload.get("plain_text") or "")]
    for key in (
        "title",
        "business_name",
        "business_address",
        "tax_line",
        "customer_name",
        "table_name",
    ):
        parts.append(str(payload.get(key) or ""))
    for line in payload.get("lines") or []:
        if isinstance(line, dict):
            parts.append(str(line.get("name") or ""))
            parts.append(str(line.get("notes") or ""))
    return "\n".join(parts)


def render_payload_raster(payload: dict, *, capabilities: dict | None = None) -> bytes:
    """
    ESC/POS GS v 0 raster bitmap, used for Devanagari where cp437 cannot encode.

    Hindi/Marathi requires Pillow built with libraqm and a Devanagari font. When
    either is missing this raises RasterUnsupported instead of printing unshaped
    tofu. Physical printer compatibility is not claimed until inspected on paper.
    """
    from PIL import Image, ImageDraw

    caps = capabilities if capabilities is not None else _raster_capabilities()
    text_blob = _payload_text_blob(payload)
    shaping = _non_cp437(text_blob)
    check_raster_support(text_blob, caps)

    width = 384 if _width_from_payload(payload) == 32 else 576
    font_path = caps["devanagari_font_path"] if shaping else caps["font_path"]
    if not font_path:
        raise RasterUnsupported("Raster font path missing. Ticket NOT printed.")
    font = _load_raster_font(font_path, 24 if width == 384 else 30, shaping=shaping)
    margin = 4
    structured = bool(
        payload.get("business_name")
        or payload.get("lines")
        or payload.get("order_id") is not None
    )
    if structured:
        text_lines = _payload_text_lines(payload)
    else:
        text_lines = (payload.get("plain_text") or "").replace("\r\n", "\n").split("\n")
    lines: list[str] = []
    for text_line in text_lines:
        lines.extend(_wrap_for_font(text_line, font, width - margin * 2))
    line_height = max(1, int(font.size * 1.4))
    height = max(1, line_height * len(lines) + margin * 2)
    image = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(image)
    y = margin
    for text_line in lines:
        draw.text((margin, y), text_line, font=font, fill=0)
        y += line_height
    bw = image.convert("1", dither=Image.Dither.NONE)
    # Pillow bit 1 = white; ESC/POS bit 1 = black dot.
    raster = bytes(byte ^ 0xFF for byte in bw.tobytes())
    row_bytes = width // 8
    out = bytearray()
    _escpos_init(out)
    out.extend(GS + b"v0" + b"\x00")
    out.extend(bytes([row_bytes & 0xFF, row_bytes >> 8, height & 0xFF, (height >> 8) & 0xFF]))
    out.extend(raster)
    out.extend(b"\r\n\r\n\r\n")
    out.extend(GS + b"V\x00")
    return bytes(out)


def _needs_raster(payload: dict) -> bool:
    if _protocol_from_payload(payload) == "plain":
        return False
    mode = _raster_mode()
    if mode == "off":
        return False
    if mode == "force":
        return True
    return _non_cp437(_payload_text_blob(payload))


def _payload_text_lines(payload: dict) -> list[str]:
    """Logical ticket lines shared by ESC/POS and plain renderers."""
    width = _width_from_payload(payload)
    title = (payload.get("title") or "RECEIPT").strip() or "RECEIPT"
    business = (payload.get("business_name") or "").strip()
    address = (payload.get("business_address") or "").strip()
    tax_line = (payload.get("tax_line") or "").strip()
    order_id = payload.get("order_id")
    table_name = payload.get("table_name") or "-"
    customer = payload.get("customer_name") or "-"
    printed_at = (payload.get("printed_at") or "").strip()
    if not printed_at:
        from datetime import datetime

        printed_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = payload.get("lines") if isinstance(payload.get("lines"), list) else []
    total_cents = int(payload.get("total_cents") or 0)
    disclaimer = (payload.get("precuenta_disclaimer") or "").strip()
    sep = "-" * width
    out: list[str] = []
    if business:
        out.append(business[:width])
        if address:
            for part in address.replace(",", "\n").split("\n"):
                part = part.strip()
                if part:
                    out.append(part[:width])
        if tax_line:
            out.append(tax_line[:width])
        out.append(sep)
    out.append(title[:width])
    if order_id is not None:
        out.append(f"Order #{order_id}")
    out.append(f"Table: {table_name}")
    out.append(f"Customer: {customer}")
    out.append(f"Printed: {printed_at}"[:width])
    out.append(sep)
    title_u = title.upper()
    is_receipt = title_u == "RECEIPT" or title_u.endswith("RECEIPT TEST")
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        qty = int(ln.get("quantity") or 1)
        name = str(ln.get("name") or "Item")
        unit = int(ln.get("price_cents") or 0)
        label = f"{qty}x {name}"
        if is_receipt:
            out.append(_pad_columns(label, _fmt_money(qty * unit), width))
        else:
            out.append(label[:width])
        notes = (ln.get("notes") or "").strip()
        if notes:
            out.append(f"  {notes}"[:width])
    if is_receipt:
        out.append(sep)
        out.append(_pad_columns("TOTAL", _fmt_money(total_cents), width))
        tse = payload.get("tse") if isinstance(payload.get("tse"), dict) else None
        if tse:
            out.append(sep)
            out.append("TSE (KassenSichV)")
            out.append(f"Serial: {tse.get('tse_serial') or '-'}"[:width])
            out.append(f"SigCounter: {tse.get('signature_counter')}"[:width])
            out.append(f"Time: {tse.get('time_start') or '-'}"[:width])
        if disclaimer:
            out.append(sep)
            for part in disclaimer.split("\n"):
                out.append(part[:width])
    out.append("")
    out.append("")
    return out


def render_payload_plain(payload: dict) -> bytes:
    """
    ASCII/UTF-8 text only for office printers (HP ENVY, etc.) on raw :9100.

    No ESC/POS controls: those print as ☺ / page breaks on non-thermal devices.
    """
    lines = _payload_text_lines(payload)
    text = "\r\n".join(lines) + "\r\n"
    return text.encode("utf-8", errors="replace")


def render_plain_text(plain_text: str, *, printed_at: str | None = None) -> bytes:
    text = (plain_text or "").replace("\r\n", "\n").replace("\r", "\n")
    if printed_at and "Printed:" not in text:
        text = text.rstrip("\n") + f"\nPrinted: {printed_at}\n"
    lines = text.split("\n")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8", errors="replace")


def render_escpos(plain_text: str) -> bytes:
    """
    Minimal ESC/POS from plain text: init, CR+LF lines, feed, cut.

    Many thermal printers treat bare LF as feed-only (staircase). Always CR+LF.
    First non-empty line is centered/bold/double (legacy fallback).
    """
    text = (plain_text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    out = bytearray()
    _escpos_init(out)
    title_done = False
    for line in lines:
        if not title_done and line.strip():
            _escpos_align(out, "center")
            _escpos_size(out, double=True)
            _escpos_emphasis(out, True)
            _escpos_line(out, line.strip())
            _escpos_emphasis(out, False)
            _escpos_size(out, double=False)
            _escpos_align(out, "left")
            title_done = True
            continue
        _escpos_line(out, line)
    _escpos_cut(out)
    return bytes(out)


def render_payload_escpos(payload: dict) -> bytes:
    """
    Richer ESC/POS from structured job payload (business header, items, bold total).

    Still monospace thermal text - not HTML/CSS. Prefer this over plain_text when
    business_name / lines are present.
    """
    width = _width_from_payload(payload)
    title = (payload.get("title") or "RECEIPT").strip() or "RECEIPT"
    lines_text = _payload_text_lines(payload)
    # Rebuild with emphasis on business + title + total using ESC/POS.
    business = (payload.get("business_name") or "").strip()
    out = bytearray()
    _escpos_init(out)

    idx = 0
    if business:
        _escpos_align(out, "center")
        _escpos_emphasis(out, True)
        _escpos_size(out, double=True)
        _escpos_line(out, business[:width])
        _escpos_size(out, double=False)
        _escpos_emphasis(out, False)
        idx = 1
        while idx < len(lines_text) and lines_text[idx] != ("-" * width):
            _escpos_line(out, lines_text[idx])
            idx += 1
        if idx < len(lines_text) and lines_text[idx] == ("-" * width):
            _escpos_line(out, lines_text[idx])
            idx += 1
        _escpos_align(out, "left")

    if idx < len(lines_text):
        _escpos_align(out, "center")
        _escpos_emphasis(out, True)
        _escpos_size(out, double=True)
        _escpos_line(out, lines_text[idx][:width])
        _escpos_size(out, double=False)
        _escpos_emphasis(out, False)
        _escpos_align(out, "left")
        idx += 1

    title_u = title.upper()
    is_receipt = title_u == "RECEIPT" or title_u.endswith("RECEIPT TEST")
    # Remaining body lines; bold TOTAL line when present.
    while idx < len(lines_text):
        line = lines_text[idx]
        if is_receipt and line.startswith("TOTAL"):
            _escpos_emphasis(out, True)
            _escpos_size(out, double=True)
            _escpos_line(out, line)
            _escpos_size(out, double=False)
            _escpos_emphasis(out, False)
        else:
            _escpos_line(out, line)
        idx += 1

    _escpos_cut(out)
    return bytes(out)


def render_job_escpos(payload: dict) -> bytes:
    """Prefer structured payload; honor print_protocol plain|escpos."""
    if not isinstance(payload, dict):
        payload = {}
    protocol = _protocol_from_payload(payload)
    structured = bool(
        payload.get("business_name")
        or payload.get("lines")
        or payload.get("order_id") is not None
    )
    printed_at = (payload.get("printed_at") or "").strip() or None
    if protocol == "plain":
        if structured:
            return render_payload_plain(payload)
        plain = payload.get("plain_text") or ""
        if not plain and payload.get("lines"):
            lines = [
                f"{ln.get('quantity', 1)}x {ln.get('name', '')}"
                for ln in payload["lines"]
                if isinstance(ln, dict)
            ]
            plain = "\n".join(lines) + "\n"
        return render_plain_text(plain, printed_at=printed_at)
    if _needs_raster(payload):
        return render_payload_raster(payload)
    if structured:
        return render_payload_escpos(payload)
    plain = payload.get("plain_text") or ""
    if not plain and payload.get("lines"):
        lines = [
            f"{ln.get('quantity', 1)}x {ln.get('name', '')}"
            for ln in payload["lines"]
            if isinstance(ln, dict)
        ]
        plain = "\n".join(lines) + "\n"
    if printed_at and "Printed:" not in plain:
        plain = plain.rstrip("\n") + f"\nPrinted: {printed_at}\n"
    return render_escpos(plain)
def resolve_printer(role: str) -> tuple[str, int]:
    role = (role or "receipt").lower()
    if role == "kitchen":
        host = _env("KITCHEN_PRINTER_HOST", _env("RECEIPT_PRINTER_HOST", "127.0.0.1"))
        port = int(_env("KITCHEN_PRINTER_PORT", _env("RECEIPT_PRINTER_PORT", "9100")) or "9100")
    elif role == "bar":
        host = _env(
            "BAR_PRINTER_HOST",
            _env("KITCHEN_PRINTER_HOST", _env("RECEIPT_PRINTER_HOST", "127.0.0.1")),
        )
        port = int(
            _env(
                "BAR_PRINTER_PORT",
                _env("KITCHEN_PRINTER_PORT", _env("RECEIPT_PRINTER_PORT", "9100")),
            )
            or "9100"
        )
    else:
        host = _env("RECEIPT_PRINTER_HOST", _env("KITCHEN_PRINTER_HOST", "127.0.0.1"))
        port = int(_env("RECEIPT_PRINTER_PORT", _env("KITCHEN_PRINTER_PORT", "9100")) or "9100")
    return host, port


def _printer_source(role: str) -> str:
    """Where the host for this role came from (env name or default)."""
    role = (role or "receipt").lower()
    if role == "kitchen":
        if _env("KITCHEN_PRINTER_HOST"):
            return "KITCHEN_PRINTER_HOST"
        if _env("RECEIPT_PRINTER_HOST"):
            return "RECEIPT_PRINTER_HOST (fallback)"
        return "default 127.0.0.1"
    if role == "bar":
        if _env("BAR_PRINTER_HOST"):
            return "BAR_PRINTER_HOST"
        if _env("KITCHEN_PRINTER_HOST"):
            return "KITCHEN_PRINTER_HOST (fallback)"
        if _env("RECEIPT_PRINTER_HOST"):
            return "RECEIPT_PRINTER_HOST (fallback)"
        return "default 127.0.0.1"
    if _env("RECEIPT_PRINTER_HOST"):
        return "RECEIPT_PRINTER_HOST"
    if _env("KITCHEN_PRINTER_HOST"):
        return "KITCHEN_PRINTER_HOST (fallback)"
    return "default 127.0.0.1"


def build_printer_report(*, dry_run: bool, probe: bool = False) -> dict:
    """
    Status payload for heartbeat → Settings → Printing.

    Reachability is a TCP connect only (no bytes sent). Model probes are opt-in
    because many printers print garbage for GS I. Probes are deduped by
    host:port so kitchen/bar/receipt sharing one IP hit once.
    """
    printers: list[dict] = []
    probed: dict[tuple[str, int], str] = {}
    reachable: dict[tuple[str, int], tuple[bool | None, str]] = {}
    caps = _raster_capabilities()
    for role in ("kitchen", "bar", "receipt"):
        host, port = resolve_printer(role)
        model = ""
        if dry_run:
            model = "dry-run (no TCP probe)"
            up, error = None, ""
        else:
            key = (host, port)
            if key not in reachable:
                reachable[key] = probe_printer_reachable(host, port)
            up, error = reachable[key]
            if probe:
                if key not in probed:
                    probed[key] = probe_printer_model(host, port)
                model = probed[key]
            else:
                model = ""
        printers.append(
            {
                "role": role,
                "host": host,
                "port": port,
                "model": model,
                "source": _printer_source(role),
                "reachable": up,
                "error": error,
            }
        )
    return {
        "dry_run": dry_run,
        "agent_version": AGENT_VERSION,
        "script_sha256": _script_sha256(),
        "raster_mode": _raster_mode(),
        "raqm_available": caps["raqm_available"],
        "raster_available": caps["raster_available"],
        "font_available": caps["font_available"],
        "font_path": caps["font_path"],
        "devanagari_font_available": caps["devanagari_font_available"],
        "devanagari_font_path": caps["devanagari_font_path"],
        "pillow_version": caps["pillow_version"],
        "printers": printers,
    }


_REACH_CACHE: dict[tuple[str, int], tuple[float, bool, str]] = {}


def probe_printer_reachable(host: str, port: int, *, max_age: float = 30.0) -> tuple[bool, str]:
    """TCP connect test for :9100; cached so a dead printer does not stall every heartbeat."""
    key = (host, port)
    now = time.monotonic()
    cached = _REACH_CACHE.get(key)
    if cached and now - cached[0] < max_age:
        return cached[1], cached[2]
    try:
        with socket.create_connection((host, port), timeout=2.0):
            result = (True, "")
    except OSError as exc:
        result = (False, str(exc)[:160])
    _REACH_CACHE[key] = (now, result[0], result[1])
    return result


def probe_printer_model(host: str, port: int) -> str:
    """
    Best-effort model probe over raw TCP :9100 (Epson-style GS I).

    OFF by default via PRINT_AGENT_PROBE. Many non-Epson / JetDirect stacks
    treat GS I as printable data → blank pages or a single glyph. Prefer
    Settings test-print buttons for live checks.
    """
    try:
        with socket.create_connection((host, port), timeout=2.0) as sock:
            sock.settimeout(1.2)
            # GS I 1 = printer model ID (Epson ESC/POS family)
            sock.sendall(GS + b"I\x01")
            chunks: list[bytes] = []
            try:
                while True:
                    block = sock.recv(128)
                    if not block:
                        break
                    chunks.append(block)
                    if len(b"".join(chunks)) > 256:
                        break
            except socket.timeout:
                pass
            raw = b"".join(chunks)
            if not raw:
                return "no-reply (common on raw :9100)"
            text = raw.split(b"\x00")[0].decode("ascii", errors="replace").strip()
            if text:
                return text[:80]
            return f"raw:{raw[:24]!r}"
    except OSError as exc:
        return f"unreachable ({exc})"


def log_printer_config(*, dry_run: bool, probe: bool) -> dict:
    """Log kitchen/bar/receipt targets at startup. Does not print jobs."""
    report = build_printer_report(dry_run=dry_run, probe=probe and not dry_run)
    for row in report["printers"]:
        print(
            f"[printers] {row['role']}={row['host']}:{row['port']} ({row['source']})",
            flush=True,
        )
    if dry_run:
        print(
            "[printers] PRINT_AGENT_DRY_RUN=1 — jobs write tmp/print-agent-last.bin "
            "(TCP to the hosts above is skipped)",
            flush=True,
        )
    else:
        print(
            "[printers] IPs come from this machine's env "
            "(KITCHEN_PRINTER_HOST / BAR_PRINTER_HOST / RECEIPT_PRINTER_HOST), "
            "not from the cloud DB.",
            flush=True,
        )
        print(
            "[printers] No paper output on start — only queued jobs "
            "(and Settings test-print buttons) send ESC/POS.",
            flush=True,
        )
        if probe:
            seen: set[tuple[str, int]] = set()
            for row in report["printers"]:
                key = (row["host"], row["port"])
                if key in seen:
                    continue
                seen.add(key)
                print(
                    f"[printers] probe {row['role']} {row['host']}:{row['port']} -> {row['model']}",
                    flush=True,
                )
        else:
            print(
                "[printers] model probe disabled (PRINT_AGENT_PROBE=0). "
                "Enable only on Epson-class printers that answer GS I without printing.",
                flush=True,
            )
    return report


def send_to_printer(role: str, data: bytes, *, dry_run: bool) -> None:
    if dry_run:
        raw_dir = _env("PRINT_AGENT_DRY_RUN_DIR")
        if raw_dir:
            out_dir = Path(raw_dir)
        else:
            script = Path(__file__).resolve()
            out_dir = script.parents[2] / "tmp" if len(script.parents) > 2 else Path("/tmp")
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "print-agent-last.bin"
        path.write_bytes(data)
        text_path = out_dir / "print-agent-last.txt"
        # Strip ESC/POS control for human-readable preview
        preview = data.decode("cp437", errors="replace")
        text_path.write_text(preview, encoding="utf-8")
        print(f"[dry-run] wrote {path} ({len(data)} bytes)", flush=True)
        return
    host, port = resolve_printer(role)
    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(data)
    print(f"[ok] sent {len(data)} bytes to {host}:{port} role={role}", flush=True)


def process_job(token: str, base: str, job: dict, *, dry_run: bool) -> None:
    job_id = job["id"]
    role = job.get("printer_role") or job.get("job_type") or "receipt"
    payload = job.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        data = render_job_escpos(payload)
        send_to_printer(role, data, dry_run=dry_run)
        _request(
            "POST",
            f"{base}/print-agent/jobs/{job_id}/complete",
            token,
            {"status": "done"},
        )
        print(f"[done] job {job_id}", flush=True)
    except Exception as exc:
        print(f"[fail] job {job_id}: {exc}", flush=True)
        try:
            _request(
                "POST",
                f"{base}/print-agent/jobs/{job_id}/complete",
                token,
                {"status": "failed", "error_message": str(exc)[:480]},
            )
        except Exception as ack_exc:
            print(f"[warn] could not ack failure for job {job_id}: {ack_exc}", flush=True)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if any(a in ("-h", "--help", "/?") for a in args):
        _print_usage()
        return 0
    if args:
        print(
            f"Unknown argument(s): {' '.join(args)}. Use -h for help.",
            file=sys.stderr,
        )
        return 2

    token = _env("PRINT_AGENT_TOKEN")
    if not token:
        _print_usage(missing_token=True)
        return 2
    base = _api_base()
    dry_run = _truthy(_env("PRINT_AGENT_DRY_RUN", "0"))
    # Default OFF: GS I probe prints garbage on many thermals (blank pages / one glyph).
    probe = _truthy(_env("PRINT_AGENT_PROBE", "0"))
    poll = float(_env("PRINT_AGENT_POLL_SEC", "2") or "2")
    print(
        f"print-agent starting version={AGENT_VERSION} "
        f"sha={_script_sha256()} base={base} dry_run={dry_run} probe={probe} poll={poll}s",
        flush=True,
    )
    startup_report = log_printer_config(dry_run=dry_run, probe=probe)
    # Refresh host list every heartbeat; never auto-probe unless PRINT_AGENT_PROBE=1.
    heartbeat_n = 0
    last_paper_log: object = None
    update_warned = False
    try:
        while True:
            try:
                heartbeat_n += 1
                report = (
                    startup_report
                    if heartbeat_n == 1
                    else build_printer_report(
                        dry_run=dry_run,
                        probe=probe and (heartbeat_n % 30 == 0),
                    )
                )
                hb = _request("POST", f"{base}/print-agent/heartbeat", token, report)
                if isinstance(hb, dict):
                    if hb.get("thermal_paper_mm") is not None:
                        paper_key = (
                            hb.get("thermal_paper_mm"),
                            hb.get("thermal_paper_columns"),
                            hb.get("thermal_print_protocol"),
                        )
                        if paper_key != last_paper_log:
                            last_paper_log = paper_key
                            print(
                                f"[config] tenant paper={hb.get('thermal_paper_mm')} mm "
                                f"({hb.get('thermal_paper_columns')} cols) "
                                f"protocol={hb.get('thermal_print_protocol') or 'escpos'}",
                                flush=True,
                            )
                    if hb.get("update_available") and not update_warned:
                        update_warned = True
                        url = hb.get("update_url") or UPDATE_URL
                        expected = hb.get("expected_agent_version") or "?"
                        print(
                            "[update] Please update your printing agent — "
                            f"a new version is available (running {AGENT_VERSION}, "
                            f"expected {expected}): {url}",
                            flush=True,
                        )
                jobs = _request("GET", f"{base}/print-agent/jobs?limit=10", token)
                if isinstance(jobs, list):
                    for job in jobs:
                        process_job(token, base, job, dry_run=dry_run)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                print(f"[poll-error] {exc}", flush=True)
            time.sleep(max(0.5, poll))
    except KeyboardInterrupt:
        print("\n[stop] interrupted — exiting", flush=True)
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        # Ctrl+C during startup / help path — no traceback.
        print("\n[stop] interrupted — exiting", flush=True)
        raise SystemExit(0)
