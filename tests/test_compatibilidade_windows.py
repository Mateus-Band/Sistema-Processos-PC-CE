from __future__ import annotations

import importlib
import os
import shutil
import sys
from pathlib import Path

from sistema_policia.config import Settings, carregar_env
from sistema_policia.db import TZ_FORTALEZA, agora_iso
from sistema_policia.parser_suite import _subprocess_kwargs, encontrar_tesseract


def test_tz_fortaleza_disponivel() -> None:
    tzdata_mod = importlib.import_module("tzdata")
    assert tzdata_mod is not None
    assert TZ_FORTALEZA.key == "America/Fortaleza"
    assert "-03:00" in agora_iso()


def test_carregar_env_sem_sobrescrever(tmp_path: Path, monkeypatch) -> None:
    env_inexistente = tmp_path / "nao_existe.env"
    assert carregar_env(env_inexistente) is False

    env_file = tmp_path / ".env"
    env_file.write_text(
        "SISTEMA_PORT=4123\nADMIN_USERNAME=teste_env\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("SISTEMA_PORT", raising=False)
    monkeypatch.setenv("ADMIN_USERNAME", "ja_definido")

    assert carregar_env(env_file) is True
    assert os.getenv("SISTEMA_PORT") == "4123"
    assert os.getenv("ADMIN_USERNAME") == "ja_definido"

    cfg = Settings.from_env()
    assert cfg.port == 4123
    assert cfg.admin_username == "ja_definido"


def test_encontrar_tesseract_env_e_windows_paths(tmp_path: Path, monkeypatch) -> None:
    fake_env_bin = tmp_path / "custom" / "tesseract.exe"
    fake_env_bin.parent.mkdir(parents=True)
    fake_env_bin.write_text("stub", encoding="utf-8")

    monkeypatch.setenv("TESSERACT_CMD", f'"{fake_env_bin}"')
    assert encontrar_tesseract() == str(fake_env_bin)

    monkeypatch.delenv("TESSERACT_CMD", raising=False)
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(sys, "platform", "win32")

    win_tess = tmp_path / "ProgramFiles" / "Tesseract-OCR" / "tesseract.exe"
    win_tess.parent.mkdir(parents=True)
    win_tess.write_text("stub", encoding="utf-8")

    monkeypatch.setenv("ProgramFiles", str(tmp_path / "ProgramFiles"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "ProgramFiles86"))
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    assert encontrar_tesseract() == str(win_tess)


def test_subprocess_kwargs_por_plataforma(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    win_kwargs = _subprocess_kwargs()
    assert "creationflags" in win_kwargs
    assert isinstance(win_kwargs["creationflags"], int)

    monkeypatch.setattr(sys, "platform", "linux")
    assert _subprocess_kwargs() == {}
