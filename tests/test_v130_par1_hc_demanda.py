from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import sqlite3

import pytest
from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import agora_local, connect_db, init_db
from sistema_policia.parser_suite import extrair_dados_pdf_suite
from sistema_policia.services.alertas import avaliar_alertas_ativos_usuario
from sistema_policia.services.processos import buscar_processos
from sistema_policia.web.app import create_app
from tests.conftest import extrair_csrf, gerar_pdf_suite_sintetico

_HC_SAMPLE_PATH = Path("/home/mateus-band/Downloads/10051043720202665_HC.pdf")


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    return extrair_csrf(resp.text)


@pytest.mark.skipif(not _HC_SAMPLE_PATH.exists(), reason="PDF real de exemplo HC não está em Downloads")
def test_parser_detecta_hc_no_pdf_real():
    dados = extrair_dados_pdf_suite(_HC_SAMPLE_PATH.read_bytes(), filename=_HC_SAMPLE_PATH.name)
    assert dados.nup == "10051.043720/2026-65"
    assert dados.eh_hc is True
    assert dados.prioridade_sugerida == "URGENTE"


def test_parser_hc_sintetico_e_nao_hc():
    pdf_hc = gerar_pdf_suite_sintetico(
        nup="10051.077777/2026-01",
        assunto="JUDICIAL - CITAÇÃO / INTIMAÇÃO / NOTIFICAÇÃO",
        interessado="DELEGACIA REGIONAL",
        prioridade="Normal",
        corpo_pag2="Encaminhamos expediente referente ao HABEAS CORPUS CRIMINAL preventivo impetrado.",
    )
    dados_hc = extrair_dados_pdf_suite(pdf_hc, filename="10051077777202601.pdf")
    assert dados_hc.eh_hc is True
    assert dados_hc.prioridade_sugerida == "URGENTE"

    pdf_comum = gerar_pdf_suite_sintetico(
        nup="10051.077778/2026-02",
        assunto="PESSOAL - FÉRIAS",
        interessado="SERVIDOR COMUM",
        prioridade="Normal",
        corpo_pag2="Requerimento ordinário de escala anual de férias.",
    )
    dados_comum = extrair_dados_pdf_suite(pdf_comum, filename="1005107778202602.pdf")
    assert dados_comum.eh_hc is False
    assert dados_comum.prioridade_sugerida == "NORMAL"


def test_migracao_hc_e_origem_tipo_em_banco_legado(tmp_path):
    db_path = tmp_path / "legado_par1.db"
    conn = connect_db(db_path)
    try:
        init_db(conn)
        conn.executescript(
            """
            CREATE TABLE processos_legado (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nup TEXT NOT NULL UNIQUE,
                nup_digitos TEXT NOT NULL DEFAULT '',
                assunto TEXT NOT NULL DEFAULT '',
                resumo_gabinete TEXT NOT NULL DEFAULT '',
                etiqueta_outros_texto TEXT NOT NULL DEFAULT '',
                trecho_sugerido TEXT NOT NULL DEFAULT '',
                categoria_interna TEXT NOT NULL DEFAULT '',
                interessado TEXT NOT NULL DEFAULT '',
                orgao_origem TEXT NOT NULL DEFAULT '',
                unidade_atual TEXT NOT NULL DEFAULT '',
                nivel_acesso TEXT NOT NULL DEFAULT 'Normal',
                prioridade TEXT NOT NULL DEFAULT 'NORMAL',
                status TEXT NOT NULL DEFAULT 'AGUARDANDO_DISTRIBUICAO',
                prazo TEXT,
                responsavel_id INTEGER,
                ultimo_responsavel_id INTEGER,
                criado_por_id INTEGER NOT NULL DEFAULT 1,
                qtd_entradas INTEGER NOT NULL DEFAULT 1,
                foi_retorno INTEGER NOT NULL DEFAULT 0,
                data_abertura_suite TEXT NOT NULL DEFAULT '',
                texto_extraido TEXT NOT NULL DEFAULT '',
                usou_ocr INTEGER NOT NULL DEFAULT 0,
                observacao_atual TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT '2026-12-01T10:00:00-03:00',
                atualizado_em TEXT NOT NULL DEFAULT '2026-12-01T10:00:00-03:00',
                distribuido_em TEXT,
                concluido_em TEXT
            );
            DROP TABLE processos;
            ALTER TABLE processos_legado RENAME TO processos;
            """
        )
        cols_antes = {str(r[1]) for r in conn.execute("PRAGMA table_info(processos)").fetchall()}
        assert "eh_hc" not in cols_antes
        assert "origem_tipo" not in cols_antes

        init_db(conn)
        init_db(conn)
        cols_depois = {str(r[1]) for r in conn.execute("PRAGMA table_info(processos)").fetchall()}
        assert {"eh_hc", "origem_tipo"}.issubset(cols_depois)
    finally:
        conn.close()


def test_fluxo_hc_prioridade_absoluta_e_demanda_interna_externa(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn: sqlite3.Connection = app.state.db

        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana_hc",
                "nome_completo": "Analista HC",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        csrf_ana = _login(client_ana, "ana_hc", "password123")
        ana_row = conn.execute("SELECT * FROM usuarios WHERE username = 'ana_hc'").fetchone()
        ana_id = int(ana_row["id"])

        hoje = agora_local().date()
        hoje_br = hoje.strftime("%d/%m/%Y")
        em_5d_br = (hoje + timedelta(days=5)).strftime("%d/%m/%Y")

        # 1. Cria processo URGENTE comum (com prazo HOJE, mais apertado) e Demanda INTERNA
        pdf_urg = gerar_pdf_suite_sintetico(
            nup="10051.080001/2026-01",
            assunto="URGENTE COMUM",
            interessado="DEPAF",
            prioridade="Urgente",
            corpo_pag2="Requisição urgente administrativa comum de escala.",
        )
        r_urg = client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Urgente administrativo comum para ordenação",
                "origem_tipo": "INTERNA",
                "prioridade_manual": "URGENTE",
                "prazo_manual": hoje_br,
                "responsavel_id": str(ana_id),
            },
            files=[("arquivos", ("10051080001202601.pdf", pdf_urg, "application/pdf"))],
            follow_redirects=True,
        )
        assert r_urg.status_code == 200

        # 2. Preview e upload de PDF HC (capa vem Normal e prazo mais longo +5d, demanda EXTERNA)
        pdf_hc = gerar_pdf_suite_sintetico(
            nup="10051.080002/2026-02",
            assunto="JUDICIAL - INTIMAÇÃO",
            interessado="VARA CRIMINAL",
            prioridade="Normal",
            corpo_pag2="Trata-se de HABEAS CORPUS impetrado em favor de paciente preso.",
        )
        r_prev = client_ana.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf_ana},
            files={"arquivo": ("10051080002202602.pdf", pdf_hc, "application/pdf")},
        )
        assert r_prev.status_code == 200
        prev_json = r_prev.json()
        assert prev_json["eh_hc"] is True
        assert prev_json["prioridade_sugerida"] == "URGENTE"

        # Mesmo enviando prioridade_manual="NORMAL", o HC força URGENTE no backend
        r_hc = client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Habeas Corpus oriundo da Vara Criminal",
                "origem_tipo": "EXTERNA",
                "eh_hc": "1",
                "prioridade_manual": "NORMAL",
                "prazo_manual": em_5d_br,
                "responsavel_id": str(ana_id),
            },
            files=[("arquivos", ("10051080002202602.pdf", pdf_hc, "application/pdf"))],
            follow_redirects=True,
        )
        assert r_hc.status_code == 200

        p_hc = conn.execute("SELECT * FROM processos WHERE nup = '10051.080002/2026-02'").fetchone()
        p_urg = conn.execute("SELECT * FROM processos WHERE nup = '10051.080001/2026-01'").fetchone()
        assert p_hc["eh_hc"] == 1
        assert p_hc["prioridade"] == "URGENTE"
        assert p_hc["origem_tipo"] == "EXTERNA"
        assert p_urg["eh_hc"] == 0
        assert p_urg["origem_tipo"] == "INTERNA"

        # 3. HC passa na frente até de outros URGENTES (mesmo com prazo mais longo)
        lista_serv = buscar_processos(conn, dict(ana_row))
        assert [it["nup"] for it in lista_serv[:2]] == ["10051.080002/2026-02", "10051.080001/2026-01"]

        html_fila = client_ana.get("/minha-fila").text
        assert html_fila.index("10051.080002/2026-02") < html_fila.index("10051.080001/2026-01")
        assert '<span class="badge badge-hc">HC</span>' in html_fila

        # 4. Filtros: Minha Fila (hc), Catalogo (hc=1, origem_tipo=INTERNA/EXTERNA) e Busca Rapida
        fila_hc = client_ana.get("/minha-fila?filtro=hc").text
        assert "10051.080002/2026-02" in fila_hc
        assert "10051.080001/2026-01" not in fila_hc

        cat_hc = client_ana.get("/catalogo?hc=1").text
        assert "10051.080002/2026-02" in cat_hc
        assert "10051.080001/2026-01" not in cat_hc

        cat_int = client_ana.get("/catalogo?origem_tipo=INTERNA").text
        assert "10051.080001/2026-01" in cat_int
        assert "10051.080002/2026-02" not in cat_int

        cat_ext = client_ana.get("/catalogo?origem_tipo=EXTERNA").text
        assert "10051.080002/2026-02" in cat_ext
        assert "10051.080001/2026-01" not in cat_ext

        r_rap = client_ana.get("/api/busca-rapida?q=10051080002")
        assert r_rap.status_code == 200
        res_rap = r_rap.json()["resultados"]
        assert len(res_rap) == 1
        assert res_rap[0]["eh_hc"] is True
        assert res_rap[0]["origem_tipo"] == "EXTERNA"

        # Alertas priorizam HC no topo com prefixo [HC]
        alertas = avaliar_alertas_ativos_usuario(conn, dict(ana_row))
        assert alertas[0]["processo_id"] == int(p_hc["id"])
        assert alertas[0]["eh_hc"] is True
        assert "[HC]" in alertas[0]["titulo"]

        # 5. Edição na ficha do processo (marca urgente comum como HC + muda para EXTERNA; desmarca HC do outro)
        r_det = client_ana.get(f"/processos/{p_hc['id']}").text
        assert "badge-hc" in r_det
        assert "Demanda Externa" in r_det

        client_ana.post(
            f"/processos/{p_urg['id']}/atribuir",
            data={
                "csrf_token": csrf_ana,
                "responsavel_id": str(ana_id),
                "resumo_gabinete": "Agora marcado manualmente como HC Externo",
                "origem_tipo": "EXTERNA",
                "atualizar_hc": "1",
                "eh_hc": "1",
                "prioridade": "NORMAL",
                "prazo": hoje_br,
            },
        )
        p_urg_dep = conn.execute("SELECT eh_hc, prioridade, origem_tipo FROM processos WHERE id = ?", (p_urg["id"],)).fetchone()
        assert p_urg_dep["eh_hc"] == 1
        assert p_urg_dep["prioridade"] == "URGENTE"
        assert p_urg_dep["origem_tipo"] == "EXTERNA"
