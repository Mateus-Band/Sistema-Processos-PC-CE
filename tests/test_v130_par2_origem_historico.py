from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import agora_local, connect_db, init_db
from sistema_policia.services.processos import buscar_processos
from sistema_policia.web.app import create_app
from tests.conftest import extrair_csrf, gerar_pdf_suite_sintetico


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    return extrair_csrf(resp.text)


def test_migracao_origem_setor_e_backfill_historico_responsaveis(tmp_path):
    db_path = tmp_path / "legado_par2.db"
    conn = connect_db(db_path)
    try:
        init_db(conn)
        conn.execute(
            """
            INSERT INTO usuarios (username, nome_completo, senha_hash, papel, criado_em)
            VALUES ('ana_leg', 'Ana Legada', 'h', 'ANALISTA', '2026-12-01T09:00:00-03:00')
            """
        )
        ana_id = int(conn.execute("SELECT id FROM usuarios WHERE username = 'ana_leg'").fetchone()["id"])

        conn.executescript(
            """
            DROP TABLE processo_responsaveis_historico;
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
                eh_hc INTEGER NOT NULL DEFAULT 0,
                origem_tipo TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'NA_FILA',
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
        conn.execute(
            """
            INSERT INTO processos (
                nup, nup_digitos, assunto, responsavel_id, ultimo_responsavel_id,
                criado_por_id, distribuido_em
            ) VALUES (
                '10051.071111/2026-01', '10051071111202601', 'PROCESSO ANTIGO',
                ?, ?, 1, '2026-12-01T11:30:00-03:00'
            )
            """,
            (ana_id, ana_id),
        )
        conn.commit()

        cols_antes = {str(r[1]) for r in conn.execute("PRAGMA table_info(processos)").fetchall()}
        assert "origem_setor_id" not in cols_antes
        assert "origem_setor_nome" not in cols_antes

        init_db(conn)
        init_db(conn)  # Verifica idempotencia

        cols_depois = {str(r[1]) for r in conn.execute("PRAGMA table_info(processos)").fetchall()}
        assert {"origem_setor_id", "origem_setor_nome"}.issubset(cols_depois)

        hist = conn.execute(
            "SELECT responsavel_id, responsavel_nome FROM processo_responsaveis_historico WHERE processo_id = 1"
        ).fetchall()
        assert len(hist) == 1
        assert hist[0]["responsavel_id"] == ana_id
        assert hist[0]["responsavel_nome"] == "Ana Legada"
    finally:
        conn.close()


def test_origem_setor_historico_responsaveis_retorno_manual_e_textos_limpos(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn: sqlite3.Connection = app.state.db

        # Cria duas analistas para testar passagem de responsabilidade
        for uname, fnome in (("ana_pass", "Ana Silva"), ("carlos_pass", "Carlos Souza")):
            client_chefe.post(
                "/admin/usuarios",
                data={
                    "csrf_token": csrf_chefe,
                    "username": uname,
                    "nome_completo": fnome,
                    "papel": "ANALISTA",
                    "disponibilidade": "ATIVO",
                    "senha": "password123",
                },
            )
        # Cria setor específico de origem e destino
        client_chefe.post(
            "/admin/setores",
            data={"csrf_token": csrf_chefe, "nome": "DEPAF - Finanças", "sigla": "DEPAF", "ordem": "5"},
        )
        setor_depaf = conn.execute("SELECT id FROM setores_destino WHERE nome = 'DEPAF - Finanças'").fetchone()
        setor_1 = conn.execute("SELECT id FROM setores_destino WHERE nome = 'Setor 1'").fetchone()
        ana_row = conn.execute("SELECT * FROM usuarios WHERE username = 'ana_pass'").fetchone()
        carlos_row = conn.execute("SELECT * FROM usuarios WHERE username = 'carlos_pass'").fetchone()
        ana_id = int(ana_row["id"])
        carlos_id = int(carlos_row["id"])

        csrf_ana = _login(client_ana, "ana_pass", "password123")
        hoje_br = agora_local().date().strftime("%d/%m/%Y")

        # Limpeza de textos de conversa / jargao nas paginas
        triagem_html = client_ana.get("/triagem").text
        for proibido in ("(separado das etiquetas)", "(Fura-fila)", "(escolha manual)", "(obrigatório para busca)", "(decidir depois)"):
            assert proibido not in triagem_html
        cat_html = client_ana.get("/catalogo").text
        assert "(BM25)" not in cat_html
        assert "(Fura-fila)" not in cat_html

        # 1. Entrada unitaria com Origem (Setor) = DEPAF - Finanças e responsavel inicial = Ana Silva
        pdf = gerar_pdf_suite_sintetico(
            nup="10051.072222/2026-02",
            assunto="ORÇAMENTO - SUPRIMENTO",
            interessado="GESTOR DEPAF",
        )
        r_up = client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Solicitação de verba oriunda do DEPAF",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(setor_depaf["id"]),
                "prazo_manual": hoje_br,
                "responsavel_id": str(ana_id),
            },
            files=[("arquivos", ("10051072222202602.pdf", pdf, "application/pdf"))],
            follow_redirects=True,
        )
        assert r_up.status_code == 200
        proc = conn.execute("SELECT * FROM processos WHERE nup = '10051.072222/2026-02'").fetchone()
        proc_id = int(proc["id"])
        assert proc["origem_setor_id"] == int(setor_depaf["id"])
        assert proc["origem_setor_nome"] == "DEPAF - Finanças"

        # Busca FTS5 e filtro do catalogo encontram pelo setor de origem
        achados_fts = buscar_processos(conn, dict(ana_row), q="DEPAF")
        assert any(it["id"] == proc_id for it in achados_fts)
        cat_setor = client_ana.get(f"/catalogo?origem_setor_id={setor_depaf['id']}").text
        assert "10051.072222/2026-02" in cat_setor
        assert "DEPAF - Finanças" in cat_setor

        # 2. Historico "Passou por": Ana -> editando com mesma pessoa nao duplica -> Carlos -> Ana
        client_ana.post(
            f"/processos/{proc_id}/atribuir",
            data={
                "csrf_token": csrf_ana,
                "responsavel_id": str(ana_id),
                "resumo_gabinete": "Solicitação de verba oriunda do DEPAF (ajustado)",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(setor_depaf["id"]),
                "prazo": hoje_br,
            },
        )
        client_ana.post(
            f"/processos/{proc_id}/atribuir",
            data={
                "csrf_token": csrf_ana,
                "responsavel_id": str(carlos_id),
                "resumo_gabinete": "Solicitação de verba oriunda do DEPAF (ajustado)",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(setor_depaf["id"]),
                "prazo": hoje_br,
                "observacao": "Encaminhado para conferência contábil",
            },
        )
        client_ana.post(
            f"/processos/{proc_id}/atribuir",
            data={
                "csrf_token": csrf_ana,
                "responsavel_id": str(ana_id),
                "resumo_gabinete": "Solicitação de verba oriunda do DEPAF (ajustado)",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(setor_depaf["id"]),
                "prazo": hoje_br,
                "observacao": "Retornou para conclusão",
            },
        )
        trail = conn.execute(
            "SELECT responsavel_nome FROM processo_responsaveis_historico WHERE processo_id = ? ORDER BY id ASC",
            (proc_id,),
        ).fetchall()
        assert [r["responsavel_nome"] for r in trail] == ["Ana Silva", "Carlos Souza", "Ana Silva"]

        det_html = client_ana.get(f"/processos/{proc_id}").text
        assert "Passou por:" in det_html
        assert "DEPAF - Finanças" in det_html
        assert "(separado das etiquetas)" not in det_html

        # 3. Excluir o setor de origem nao quebra o processo e preserva o nome historico
        r_del_setor = client_chefe.post(
            f"/admin/setores/{setor_depaf['id']}/excluir",
            data={"csrf_token": csrf_chefe},
            follow_redirects=True,
        )
        assert r_del_setor.status_code == 200
        proc_pos = conn.execute("SELECT origem_setor_id, origem_setor_nome FROM processos WHERE id = ?", (proc_id,)).fetchone()
        assert proc_pos["origem_setor_id"] is None
        assert proc_pos["origem_setor_nome"] == "DEPAF - Finanças"
        assert "DEPAF - Finanças" in client_ana.get(f"/processos/{proc_id}").text

        # 4. Clique manual em Registrar Retorno tambem marca badge Retorno (foi_retorno=1)
        client_ana.post(
            f"/processos/{proc_id}/despachar",
            data={
                "csrf_token": csrf_ana,
                "setor_id": str(setor_1["id"]),
                "anotacao": "Enviado ao Setor 1 para parecer",
                "prazo_retorno": hoje_br,
            },
        )
        desp = conn.execute("SELECT id FROM despachos_externos WHERE processo_id = ?", (proc_id,)).fetchone()
        r_ret = client_ana.post(
            f"/despachos/{desp['id']}/retorno",
            data={"csrf_token": csrf_ana, "observacao_retorno": "Voltou assinado"},
            follow_redirects=True,
        )
        assert r_ret.status_code == 200

        proc_ret = conn.execute("SELECT status, foi_retorno, qtd_entradas FROM processos WHERE id = ?", (proc_id,)).fetchone()
        assert proc_ret["status"] == "EM_ANALISE"
        assert proc_ret["foi_retorno"] == 1
        assert proc_ret["qtd_entradas"] == 2
        assert "Retorno (2ª entrada)" in client_ana.get(f"/processos/{proc_id}").text
        assert "10051.072222/2026-02" in client_ana.get("/catalogo?retornos=1").text
