from __future__ import annotations

import re
from pathlib import Path

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.web.app import create_app


def gerar_pdf_suite_sintetico(
    *,
    nup: str,
    assunto: str,
    interessado: str,
    prioridade: str = "Normal",
    nivel_acesso: str = "Restrito",
    prazo_capa: str = "",
    corpo_pag2: str = "Requerimento referente à readaptação funcional do servidor.",
) -> bytes:
    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((130, 90), "Sistema Único Integrado de Tramitação Eletrônica", fontsize=12)
    p1.insert_text((160, 125), f"NUP {nup}", fontsize=18)
    p1.insert_text((230, 150), "18/11/2026 às 08:41", fontsize=10)
    p1.insert_text((65, 200), "Assunto", fontsize=10)
    p1.insert_text((65, 215), assunto, fontsize=10)
    p1.insert_text((65, 270), "Órgão/Unidade de abertura", fontsize=10)
    p1.insert_text((65, 286), "POLÍCIA CIVIL - PCCE\nPROTOCOLO PCCE - DEPAF/PROTOCOLO", fontsize=9)
    p1.insert_text((65, 330), "Interessado", fontsize=10)
    p1.insert_text((65, 345), interessado, fontsize=10)

    p1.insert_text((395, 270), "Nível de acesso", fontsize=10)
    p1.insert_text((395, 286), nivel_acesso, fontsize=10)
    p1.insert_text((395, 320), "Nível de prioridade", fontsize=10)
    p1.insert_text((395, 336), prioridade, fontsize=10)
    if prazo_capa:
        p1.insert_text((395, 370), "Prazo", fontsize=10)
        p1.insert_text((395, 386), prazo_capa, fontsize=10)

    p1.insert_text((65, 420), "Situação atual em 02/12/2026 às 13:13", fontsize=10)
    p1.insert_text((65, 435), "Em análise", fontsize=10)
    p1.insert_text((65, 470), "Unidade atual", fontsize=10)
    p1.insert_text((65, 485), "POLÍCIA CIVIL - PCCE\nGABINETE DO DELEGADO GERAL - DG/GABDG", fontsize=9)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((65, 45), f"NUP {nup} p.002", fontsize=9)
    p2.insert_text((65, 110), corpo_pag2, fontsize=10)

    raw = doc.tobytes()
    doc.close()
    return raw


def extrair_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m is not None, "Token CSRF não encontrado no HTML"
    return m.group(1)


@pytest.fixture
def settings_tmp(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        admin_username="chefe",
        admin_initial_password="chefe_password_123",
        alert_check_interval_seconds=0,
        force_password_change_first_login=False,
    )


@pytest.fixture
def client(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as tc:
        yield tc
