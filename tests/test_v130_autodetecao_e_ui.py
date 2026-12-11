from __future__ import annotations

from pathlib import Path
import sqlite3

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.parser_suite import extrair_dados_pdf_suite
from sistema_policia.services.processos import (
    sugerir_etiquetas_para_pdf,
    sugerir_origem_setor,
)
from sistema_policia.web.app import create_app
from tests.conftest import extrair_csrf, gerar_pdf_suite_sintetico

_PDF_READAPTACAO = Path("/home/mateus-band/Downloads/10051039933202692.pdf")
_PDF_HC_REAL = Path("/home/mateus-band/Downloads/10051043720202665_HC.pdf")


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    return extrair_csrf(resp.text)


def _criar_pdf_capa_personalizado(
    *,
    nup: str,
    assunto: str,
    interessado: str,
    orgao: str,
    unidade: str = "POLÍCIA CIVIL - PCCE GABINETE DO DELEGADO GERAL - DG/GABDG",
    data_abertura: str = "07/12/2026 às 10:00",
    prazo_capa: str = "",
    corpo_pag2: str = "",
) -> bytes:
    doc = fitz.open()
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((130, 80), "Sistema Único Integrado de Tramitação Eletrônica", fontsize=12)
    p1.insert_text((160, 115), f"NUP {nup}", fontsize=16)
    p1.insert_text((230, 140), data_abertura, fontsize=10)
    p1.insert_text((65, 190), "Assunto", fontsize=10)
    p1.insert_text((65, 206), assunto, fontsize=10)
    p1.insert_text((65, 250), "Órgão/Unidade de abertura", fontsize=10)
    p1.insert_text((65, 266), orgao, fontsize=9)
    p1.insert_text((65, 315), "Interessado", fontsize=10)
    p1.insert_text((65, 331), interessado, fontsize=10)
    p1.insert_text((395, 250), "Nível de acesso", fontsize=10)
    p1.insert_text((395, 266), "Restrito", fontsize=10)
    p1.insert_text((395, 305), "Nível de prioridade", fontsize=10)
    p1.insert_text((395, 321), "Normal", fontsize=10)
    if prazo_capa:
        p1.insert_text((395, 355), "Prazo", fontsize=10)
        p1.insert_text((395, 371), prazo_capa, fontsize=10)
    p1.insert_text((65, 420), "Unidade atual", fontsize=10)
    p1.insert_text((65, 436), unidade, fontsize=9)

    if corpo_pag2:
        p2 = doc.new_page(width=595, height=842)
        p2.insert_text((65, 45), f"NUP {nup} p.002", fontsize=9)
        p2.insert_text((65, 100), corpo_pag2, fontsize=10)

    out = doc.tobytes()
    doc.close()
    return out


@pytest.mark.skipif(not _PDF_READAPTACAO.exists(), reason="PDF real de readaptação não disponível em Downloads")
def test_autodetecao_em_pdf_real_readaptacao():
    d = extrair_dados_pdf_suite(_PDF_READAPTACAO.read_bytes(), filename=_PDF_READAPTACAO.name)
    assert d.eh_hc is False
    assert d.origem_tipo_sugerido == "INTERNA"
    assert d.prazo_sugerido == ""  # "pelo prazo de 365 dias" do laudo não gera falso positivo
    assert d.trecho_sugerido.startswith("Requerimento - DPC Luiza Carolina")


@pytest.mark.skipif(not _PDF_HC_REAL.exists(), reason="PDF real de HC não disponível em Downloads")
def test_autodetecao_em_pdf_real_hc():
    d = extrair_dados_pdf_suite(_PDF_HC_REAL.read_bytes(), filename=_PDF_HC_REAL.name)
    assert d.eh_hc is True
    assert d.prioridade_sugerida == "URGENTE"
    assert d.origem_tipo_sugerido == "EXTERNA"
    assert not d.trecho_sugerido.upper().startswith("COMUNICAÇÃO INTERNA")
    assert "12ª Vara Federal" in d.trecho_sugerido


def test_parser_autodetecao_origem_prazo_e_trecho():
    # 1. Externa por interessado/orgao + prazo por data contextual ("responder até")
    pdf_mp = _criar_pdf_capa_personalizado(
        nup="10051.091001/2026-01",
        assunto="JUDICIAL - REQUISIÇÃO",
        interessado="MINISTÉRIO PÚBLICO DO ESTADO DO CEARÁ",
        orgao="MINISTÉRIO PÚBLICO DO ESTADO DO CEARÁ",
        corpo_pag2="Solicita informações sobre inquérito policial, responder até 22/12/2026.",
    )
    d_mp = extrair_dados_pdf_suite(pdf_mp, filename="10051091001202601.pdf")
    assert d_mp.origem_tipo_sugerido == "EXTERNA"
    assert d_mp.prazo_sugerido == "2026-12-22"

    # 2. Externa por órgão externo diferente de PCCE
    pdf_ssp = _criar_pdf_capa_personalizado(
        nup="10051.091002/2026-02",
        assunto="GESTÃO ADMINISTRATIVA",
        interessado="SECRETARIA DA SEGURANÇA",
        orgao="SSPDS - SECRETARIA DA SEGURANÇA PÚBLICA",
        data_abertura="07/12/2026 às 09:00",  # segunda-feira
        corpo_pag2=(
            "COMUNICAÇÃO INTERNA Nº 10/2026\n\n"
            "A Sua Excelência o Senhor\n"
            "Delegado-Geral da PCCE\n\n"
            "Solicitamos providências urgentes no prazo improrrogável de 5 (cinco) dias úteis para resposta ao expediente."
        ),
    )
    d_ssp = extrair_dados_pdf_suite(pdf_ssp, filename="10051091002202602.pdf")
    assert d_ssp.origem_tipo_sugerido == "EXTERNA"
    assert d_ssp.prazo_sugerido == "2026-12-14"  # +5 dias úteis a partir de seg 07/12
    assert not d_ssp.trecho_sugerido.upper().startswith("COMUNICAÇÃO INTERNA")
    assert "providências urgentes" in d_ssp.trecho_sugerido

    # 3. Interna + prazo curto em horas + ignorar prazo de 365 dias no fallback
    pdf_horas = _criar_pdf_capa_personalizado(
        nup="10051.091003/2026-03",
        assunto="PESSOAL - FÉRIAS",
        interessado="SERVIDOR PCCE",
        orgao="POLÍCIA CIVIL - PCCE COGEP",
        data_abertura="10/12/2026 às 14:00",
        corpo_pag2="Requerimento interno para cumprimento em até 48 horas no setor.",
    )
    d_horas = extrair_dados_pdf_suite(pdf_horas, filename="10051091003202603.pdf")
    assert d_horas.origem_tipo_sugerido == "INTERNA"
    assert d_horas.prazo_sugerido == "2026-12-12"

    # 4. Incerto quando protocolo genérico sem marcadores internos/externos + rejeita 365 dias
    pdf_inc = _criar_pdf_capa_personalizado(
        nup="10051.091004/2026-04",
        assunto="ASSUNTO DIVERSO",
        interessado="JOÃO PEREIRA",
        orgao="POLÍCIA CIVIL - PCCE PROTOCOLO PCCE - DEPAF/PROTOCOLO",
        corpo_pag2="Afastamento concedido pelo prazo de 365 (trezentos e sessenta e cinco) dias corridos.",
    )
    d_inc = extrair_dados_pdf_suite(pdf_inc, filename="10051091004202604.pdf")
    assert d_inc.origem_tipo_sugerido == ""
    assert d_inc.prazo_sugerido == ""


def test_sugestoes_setor_etiquetas_preview_lote_override_unitario_e_estilo(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn: sqlite3.Connection = app.state.db

        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana_auto",
                "nome_completo": "Analista Auto",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        client_chefe.post(
            "/admin/setores",
            data={"csrf_token": csrf_chefe, "nome": "Assessoria Jurídica", "sigla": "ASJUR", "ordem": "5"},
        )
        client_chefe.post(
            "/admin/setores",
            data={"csrf_token": csrf_chefe, "nome": "DEPAF - Finanças", "sigla": "DEPAF", "ordem": "6"},
        )
        client_chefe.post(
            "/admin/etiquetas",
            data={"csrf_token": csrf_chefe, "nome": "Cannabis Terapêutica", "cor": "#0f766e", "ordem": "15"},
        )

        ana_id = int(conn.execute("SELECT id FROM usuarios WHERE username = 'ana_auto'").fetchone()["id"])
        asjur_id = int(conn.execute("SELECT id FROM setores_destino WHERE sigla = 'ASJUR'").fetchone()["id"])
        depaf_id = int(conn.execute("SELECT id FROM setores_destino WHERE sigla = 'DEPAF'").fetchone()["id"])
        et_jud_id = int(conn.execute("SELECT id FROM etiquetas WHERE nome = 'Judicial / MP'").fetchone()["id"])
        et_cannabis_id = int(conn.execute("SELECT id FROM etiquetas WHERE nome = 'Cannabis Terapêutica'").fetchone()["id"])
        et_outros_id = int(conn.execute("SELECT id FROM etiquetas WHERE lower(nome) = 'outros'").fetchone()["id"])

        # Não dá falso positivo para Setor 1 / Setor 2 em órgão desconhecido
        assert (
            sugerir_origem_setor(
                conn,
                orgao_origem="CORPO DE BOMBEIROS MILITAR DO CEARÁ",
                interessado="TERCEIRO",
                texto_extraido="Texto simples sem menção a setores internos.",
            )
            is None
        )

        # Não inclui 'Outros' nas etiquetas sugeridas
        tags_test = sugerir_etiquetas_para_pdf(
            conn,
            assunto="JUDICIAL - INTIMAÇÃO",
            interessado="12ª VARA FEDERAL CE",
            trecho="Expediente referente ao HABEAS CORPUS e pedido de cannabis.",
            eh_hc=True,
            origem_tipo="EXTERNA",
        )
        assert et_jud_id in tags_test
        assert et_cannabis_id in tags_test
        assert et_outros_id not in tags_test

        csrf_ana = _login(client_ana, "ana_auto", "password123")
        pdf_auto = _criar_pdf_capa_personalizado(
            nup="10051.092001/2026-01",
            assunto="JUDICIAL - CITAÇÃO / INTIMAÇÃO / NOTIFICAÇÃO",
            interessado="12ª VARA FEDERAL CE",
            orgao="POLÍCIA CIVIL - PCCE ASSESSORIA JURÍDICA - DG/ASJUR",
            corpo_pag2="Expediente de HABEAS CORPUS referente a uso de cannabis com resposta até 24/12/2026.",
        )

        # 1. Preview retorna sugestões completas
        prev = client_ana.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf_ana},
            files={"arquivo": ("10051092001202601.pdf", pdf_auto, "application/pdf")},
        ).json()
        assert prev["eh_hc"] is True
        assert prev["prioridade_sugerida"] == "URGENTE"
        assert prev["origem_tipo_sugerido"] == "EXTERNA"
        assert prev["origem_setor_id_sugerido"] == asjur_id
        assert et_jud_id in prev["etiqueta_ids_sugeridas"]
        assert et_cannabis_id in prev["etiqueta_ids_sugeridas"]
        assert et_outros_id not in prev["etiqueta_ids_sugeridas"]
        assert prev["prazo_sugerido"] == "2026-12-24"

        # 2. Lote aplica autodetecção completa sem quebrar resumo vazio ("Pendente de resumo")
        r_lote = client_ana.post(
            "/triagem/upload",
            data={"csrf_token": csrf_ana, "modo": "lote"},
            files=[("arquivos", ("10051092001202601.pdf", pdf_auto, "application/pdf"))],
            follow_redirects=True,
        )
        assert r_lote.status_code == 200
        p_lote = conn.execute("SELECT * FROM processos WHERE nup = '10051.092001/2026-01'").fetchone()
        assert p_lote["resumo_gabinete"] == ""
        assert p_lote["status"] == "AGUARDANDO_DISTRIBUICAO"
        assert p_lote["eh_hc"] == 1
        assert p_lote["prioridade"] == "URGENTE"
        assert p_lote["origem_tipo"] == "EXTERNA"
        assert p_lote["origem_setor_id"] == asjur_id
        assert p_lote["prazo"] == "2026-12-24"
        tags_lote = {
            int(r["etiqueta_id"])
            for r in conn.execute("SELECT etiqueta_id FROM processo_etiquetas WHERE processo_id = ?", (p_lote["id"],)).fetchall()
        }
        assert et_jud_id in tags_lote
        assert et_cannabis_id in tags_lote

        # 3. Unitário permite sobrescrita manual de todos os campos detectados
        pdf_unit = _criar_pdf_capa_personalizado(
            nup="10051.092002/2026-02",
            assunto="JUDICIAL - INTIMAÇÃO",
            interessado="VARA FEDERAL",
            orgao="POLÍCIA CIVIL - PCCE ASSESSORIA JURÍDICA - DG/ASJUR",
            corpo_pag2="Responder até 24/12/2026 sobre processo judicial.",
        )
        r_unit = client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Resumo editado manualmente pelo operador",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(depaf_id),
                "etiqueta_ids": [str(et_outros_id)],
                "etiqueta_outros_texto": "Demanda financeira ajustada",
                "prazo_manual": "28/12/2026",
                "responsavel_id": str(ana_id),
            },
            files=[("arquivos", ("10051092002202602.pdf", pdf_unit, "application/pdf"))],
            follow_redirects=True,
        )
        assert r_unit.status_code == 200
        p_unit = conn.execute("SELECT * FROM processos WHERE nup = '10051.092002/2026-02'").fetchone()
        assert p_unit["resumo_gabinete"] == "Resumo editado manualmente pelo operador"
        assert p_unit["origem_tipo"] == "INTERNA"
        assert p_unit["origem_setor_id"] == depaf_id
        assert p_unit["prazo"] == "2026-12-28"
        tags_unit = {
            int(r["etiqueta_id"])
            for r in conn.execute("SELECT etiqueta_id FROM processo_etiquetas WHERE processo_id = ?", (p_unit["id"],)).fetchall()
        }
        assert tags_unit == {et_outros_id}

        # 4. CSS e JS do estilo retangular (branco despreenchido -> verde preenchido + borda dourada)
        css = client_ana.get("/static/styles.css").text
        assert "background: #ffffff;" in css
        assert ".segmented-opt.is-selected" in css
        assert "border-color: var(--gold);" in css
        assert ".opt-externa:has(input:checked)" not in css

        js = client_ana.get("/static/app.js").text
        assert "iniciarSegmentedToggles" in js
        assert "origem_tipo_sugerido" in js
