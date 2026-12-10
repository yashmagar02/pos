"""Tests for the local installation config generator (M7b)."""

from __future__ import annotations

import importlib.util
import os
import stat
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "generate_local_config.py"
_spec = importlib.util.spec_from_file_location("generate_local_config", _SCRIPT)
assert _spec and _spec.loader
generate_local_config = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(generate_local_config)


def test_apply_secrets_replaces_and_appends() -> None:
    text = "SECRET_KEY=placeholder\nOTHER=1\n"
    out = generate_local_config.apply_secrets(
        text, {"SECRET_KEY": "new", "POSTGRES_PASSWORD": "pg"}
    )
    assert "SECRET_KEY=new" in out
    assert "POSTGRES_PASSWORD=pg" in out
    assert "OTHER=1" in out
    assert "placeholder" not in out


def test_main_writes_private_config_and_refuses_overwrite(tmp_path: Path) -> None:
    template = tmp_path / "template.env"
    template.write_text("SECRET_KEY=x\nREFRESH_SECRET_KEY=y\n", encoding="utf-8")
    output = tmp_path / "config.env"

    assert generate_local_config.main(["--template", str(template), "--output", str(output)]) == 0
    body = output.read_text(encoding="utf-8")
    lines = body.splitlines()
    # Compare whole lines: a generated REFRESH_SECRET_KEY can start with "x" and
    # would otherwise look like the placeholder SECRET_KEY=x.
    assert "SECRET_KEY=x" not in lines
    assert "REFRESH_SECRET_KEY=y" not in lines
    assert "POSTGRES_PASSWORD=" in body
    if os.name != "nt":
        assert stat.S_IMODE(output.stat().st_mode) == 0o600

    # Second run must not overwrite a live configuration.
    assert generate_local_config.main(["--template", str(template), "--output", str(output)]) == 1
