from __future__ import annotations

import shutil
from pathlib import Path

import pymupdf as fitz
import pytest

from sistema_policia.parser_suite import extrair_dados_pdf_suite, normalizar_nup


def _criar_pdf_capa_suite(
    nup: str = "10051.099999/2026-11",
    assunto: str = "PESSOAL - DESIGNAÇÃO DE UNIDADE DE EXERCÍCIO",
    interessado: str = "SERVIDOR FICTÍCIO TESTE",
    orgao: str = "POLÍCIA CIVIL - PCCE\nPROTOCOLO PCCE - DEPAF/PROTOCOLO",
    nivel_acesso: str = "Restrito",
    prioridade: str = "Urgente",
    com_kerning_quebrado: bool = True,
) -> bytes:
    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((130, 90), "Sistema Único Integrado de Tramitação Eletrônica", fontsize=12)
    p1.insert_text((160, 125), f"NUP {nup}", fontsize=18)
    p1.insert_text((230, 150), "18/11/2026 às 08:41", fontsize=10)

    rot_assunto = "Assunt o" if com_kerning_quebrado else "Assunto"
    p1.insert_text((65, 200), rot_assunto, fontsize=10)
    p1.insert_text((65, 215), assunto, fontsize=10)

    rot_orgao = "Ó rgão/Unidade de abertura" if com_kerning_quebrado else "Órgão/Unidade de abertura"
    p1.insert_text((65, 270), rot_orgao, fontsize=10)
    p1.insert_text((65, 286), orgao, fontsize=9)
    p1.insert_text((65, 330), "Interessado", fontsize=10)
    p1.insert_text((65, 345), interessado, fontsize=10)

    p1.insert_text((395, 270), "Nível de acesso", fontsize=10)
    p1.insert_text((395, 286), nivel_acesso, fontsize=10)
    p1.insert_text((395, 320), "Nível de prioridade", fontsize=10)
    p1.insert_text((395, 336), prioridade, fontsize=10)
    p1.insert_text((395, 370), "Prazo", fontsize=10)
    p1.insert_text((395, 386), "30/12/2026 (15 dias)", fontsize=10)

    p1.insert_text((65, 420), "Situação atual em 02/12/2026 às 13:13", fontsize=10)
    p1.insert_text((65, 435), "Em análise", fontsize=10)
    p1.insert_text((65, 470), "Unidade atual", fontsize=10)
    p1.insert_text((65, 485), "POLÍCIA CIVIL - PCCE\nGABINETE DO DELEGADO GERAL - DG/GABDG", fontsize=9)

    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((65, 45), f"NUP {nup} p.002", fontsize=9)
    p2.insert_text((65, 110), "Ref. ao NUP nº 10051.000001/2024-00", fontsize=10)
    p2.insert_text(
        (65, 140),
        "Trata-se de expediente oriundo da DECOR solicitando remoção de servidor para readaptação funcional.",
        fontsize=10,
    )

    data = doc.tobytes()
    doc.close()
    return data


def _criar_pdf_despacho() -> bytes:
    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((170, 90), "FOLHA DE INFORMAÇÃO E DESPACHO", fontsize=12)
    p1.insert_text((440, 90), "Data: 30/11/2026", fontsize=10)
    p1.insert_text((65, 130), "Interessado: MARIA FICTÍCIA DA SILVA", fontsize=10)
    p1.insert_text((65, 155), "Assunto: PESSOAL - REMOÇÃO DE SERVIDOR", fontsize=10)
    p1.insert_text((390, 130), "De: PCCE/COGEP", fontsize=10)
    p1.insert_text((390, 155), "Para: PCCE/GABDG", fontsize=10)
    p1.insert_text((65, 220), "Encaminhe-se ao Gabinete do Delegado Geral.", fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


def _criar_pdf_imagem_escaneada(texto: str) -> bytes:
    """Gera um PDF contendo apenas uma imagem rasterizada (sem camada de texto)."""
    src = fitz.open()
    p = src.new_page(width=595, height=300)
    p.insert_text((40, 80), texto, fontsize=18)
    pix = p.get_pixmap(dpi=150)
    png_bytes = pix.tobytes("png")
    src.close()

    dst = fitz.open()
    p_img = dst.new_page(width=595, height=300)
    p_img.insert_image(p_img.rect, stream=png_bytes)
    out = dst.tobytes()
    dst.close()
    return out


def test_normalizar_nup():
    assert normalizar_nup("10051012345202699.pdf") == ("10051.012345/2026-99", "10051012345202699")
    assert normalizar_nup("Processo NUP 10051.012345/2026-99") == ("10051.012345/2026-99", "10051012345202699")
    assert normalizar_nup("sem numero") is None


def test_extrair_capa_suite_duas_colunas_e_kerning():
    pdf_bytes = _criar_pdf_capa_suite()
    dados = extrair_dados_pdf_suite(pdf_bytes, filename="10051099999202611.pdf")

    assert dados.origem_layout == "CAPA_SUITE"
    assert dados.nup == "10051.099999/2026-11"
    assert dados.nup_digitos == "10051099999202611"
    assert dados.assunto == "PESSOAL - DESIGNAÇÃO DE UNIDADE DE EXERCÍCIO"
    assert dados.interessado == "SERVIDOR FICTÍCIO TESTE"
    assert "PROTOCOLO PCCE" in dados.orgao_origem
    assert "GABINETE DO DELEGADO GERAL" in dados.unidade_atual
    assert dados.nivel_acesso == "Restrito"
    assert dados.prioridade_sugerida == "URGENTE"
    assert dados.prazo_sugerido == "2026-12-30"
    assert dados.trecho_sugerido.startswith("Trata-se de expediente oriundo da DECOR")
    assert dados.situacao_suite == "Em análise"
    assert "18/11/2026" in dados.data_abertura_suite
    assert dados.usou_ocr is False
    assert dados.num_paginas == 2
    assert "readaptação funcional" in dados.texto_extraido


def test_extrair_folha_despacho_com_nup_no_nome_arquivo():
    pdf_bytes = _criar_pdf_despacho()
    dados = extrair_dados_pdf_suite(pdf_bytes, filename="10051077777202655.pdf")

    assert dados.origem_layout == "DESPACHO_SUITE"
    assert dados.nup == "10051.077777/2026-55"
    assert dados.interessado == "MARIA FICTÍCIA DA SILVA"
    assert dados.assunto == "PESSOAL - REMOÇÃO DE SERVIDOR"
    assert dados.orgao_origem == "PCCE/COGEP"
    assert dados.unidade_atual == "PCCE/GABDG"


def test_fallback_ocr_quando_pdf_escaneado():
    if shutil.which("tesseract") is None:
        pytest.skip("tesseract não instalado no ambiente")
    pdf_bytes = _criar_pdf_imagem_escaneada("NUP 10051.088888/2026-44 URGENTE")
    dados = extrair_dados_pdf_suite(pdf_bytes, filename="digitalizado.pdf")

    assert dados.usou_ocr is True
    assert dados.nup == "10051.088888/2026-44"


def test_pdf_invalido_rejeitado():
    with pytest.raises(ValueError, match="PDF"):
        extrair_dados_pdf_suite(b"nao sou um pdf", filename="falso.pdf")


@pytest.mark.skipif(
    not Path("/home/mateus-band/Downloads/10051039933202692.pdf").exists(),
    reason="PDF local de amostra não disponível",
)
def test_smoke_pdf_amostra_estrutura():
    raw = Path("/home/mateus-band/Downloads/10051039933202692.pdf").read_bytes()
    dados = extrair_dados_pdf_suite(raw, filename="10051039933202692.pdf")
    assert dados.origem_layout == "CAPA_SUITE"
    assert dados.nup == "10051.039933/2026-92"
    assert dados.num_paginas == 13
    assert dados.nivel_acesso == "Restrito"
    assert dados.prioridade_sugerida == "NORMAL"
    assert "ORGANIZAÇÃO ADMINISTRATIVA" in dados.assunto
    assert "GABINETE DO DELEGADO GERAL" in dados.unidade_atual
