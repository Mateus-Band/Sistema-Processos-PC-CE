from __future__ import annotations

import io
import sqlite3
import tarfile

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import agora_local
from sistema_policia.services.processos import obter_resumo_painel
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


def test_busca_exclui_concluidos_diretorio_separado_backup_reabertura_e_exclusao(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn: sqlite3.Connection = app.state.db

        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana_par3",
                "nome_completo": "Analista Par Tres",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
            follow_redirects=True,
        )
        ana = conn.execute("SELECT id FROM usuarios WHERE username = 'ana_par3'").fetchone()
        setor = conn.execute("SELECT id FROM setores_destino WHERE ativo = 1 ORDER BY ordem ASC LIMIT 1").fetchone()
        assert ana is not None and setor is not None

        csrf_ana = _login(client_ana, "ana_par3", "password123")

        pdf_p1 = gerar_pdf_suite_sintetico(
            nup="10051.081111/2026-01",
            assunto="ARQUIVO ALFA CONTRATO",
            interessado="EMPRESA ALFA",
        )
        pdf_p2 = gerar_pdf_suite_sintetico(
            nup="10051.082222/2026-02",
            assunto="ARQUIVO BETA CONVENIO",
            interessado="EMPRESA BETA",
        )

        for nup_nome, pdf_bytes, resumo, orig_tipo in [
            ("doc_p1.pdf", pdf_p1, "Expediente exclusivo arquivo Alfa", "INTERNA"),
            ("doc_p2.pdf", pdf_p2, "Expediente exclusivo arquivo Beta", "EXTERNA"),
        ]:
            resp_up = client_ana.post(
                "/triagem/upload",
                data={
                    "csrf_token": csrf_ana,
                    "modo": "unitario",
                    "resumo_gabinete": resumo,
                    "origem_tipo": orig_tipo,
                    "origem_setor_id": str(setor["id"]),
                    "responsavel_id": str(ana["id"]),
                },
                files=[("arquivos", (nup_nome, pdf_bytes, "application/pdf"))],
                follow_redirects=True,
            )
            assert resp_up.status_code == 200

        p1 = conn.execute("SELECT id FROM processos WHERE nup = '10051.081111/2026-01'").fetchone()
        p2 = conn.execute("SELECT id FROM processos WHERE nup = '10051.082222/2026-02'").fetchone()
        p1_id = int(p1["id"])
        p2_id = int(p2["id"])

        # Concluir p1 move o PDF de data/pdfs/proc_<id> para data/concluidos/proc_<id>
        resp_concl = client_ana.post(
            f"/processos/{p1_id}/andamento",
            data={
                "csrf_token": csrf_ana,
                "novo_status": "CONCLUIDO",
                "observacao": "Concluído no Suite",
            },
            follow_redirects=True,
        )
        assert resp_concl.status_code == 200

        concl_dir_p1 = settings_tmp.concluidos_dir / f"proc_{p1_id}"
        pdfs_dir_p1 = settings_tmp.pdfs_dir / f"proc_{p1_id}"
        pdfs_dir_p2 = settings_tmp.pdfs_dir / f"proc_{p2_id}"
        assert concl_dir_p1.is_dir()
        assert len(list(concl_dir_p1.glob("*.pdf"))) == 1
        assert not pdfs_dir_p1.exists() or len(list(pdfs_dir_p1.glob("*.pdf"))) == 0
        assert len(list(pdfs_dir_p2.glob("*.pdf"))) == 1

        # Streaming do PDF concluido continua funcionando transparentemente
        pdf_resp = client_ana.get(f"/processos/{p1_id}/pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.content.startswith(b"%PDF")

        # Busca padrao no Catalogo, busca rapida e Painel ocultam concluidos por padrao
        cat_default = client_ana.get("/catalogo?q=Alfa")
        assert cat_default.status_code == 200
        assert "10051.081111/2026-01" not in cat_default.text

        cat_misto = client_ana.get("/catalogo?q=exclusivo")
        assert "10051.082222/2026-02" in cat_misto.text
        assert "10051.081111/2026-01" not in cat_misto.text

        cat_com_concluidos = client_ana.get("/catalogo?q=Alfa&incluir_concluidos=1")
        assert "10051.081111/2026-01" in cat_com_concluidos.text

        cat_status_concluido = client_ana.get("/catalogo?status=CONCLUIDO")
        assert "10051.081111/2026-01" in cat_status_concluido.text

        api_default = client_ana.get("/api/busca-rapida?q=Alfa").json()
        assert api_default["resultados"] == []

        api_incluir = client_ana.get("/api/busca-rapida?q=Alfa&incluir_concluidos=1").json()
        assert [it["nup"] for it in api_incluir["resultados"]] == ["10051.081111/2026-01"]

        painel_alfa = client_chefe.get("/painel?q=Alfa")
        assert "10051.081111/2026-01" not in painel_alfa.text
        painel_beta = client_chefe.get("/painel?q=Beta")
        assert "10051.082222/2026-02" in painel_beta.text

        # Backup completo inclui concluidos/ e pdfs/
        r_bkp = client_chefe.post("/admin/backup", data={"csrf_token": csrf_chefe})
        assert r_bkp.status_code == 200
        with tarfile.open(fileobj=io.BytesIO(r_bkp.content), mode="r:gz") as tar:
            nomes = tar.getnames()
            assert any(n.startswith(f"concluidos/proc_{p1_id}/") for n in nomes)
            assert any(n.startswith(f"pdfs/proc_{p2_id}/") for n in nomes)

        # Reabrir processo concluido devolve o PDF para data/pdfs/proc_<id>
        r_reabrir = client_ana.post(
            f"/processos/{p1_id}/andamento",
            data={
                "csrf_token": csrf_ana,
                "novo_status": "EM_ANALISE",
                "observacao": "Reaberto para diligência",
            },
            follow_redirects=True,
        )
        assert r_reabrir.status_code == 200
        assert len(list(pdfs_dir_p1.glob("*.pdf"))) == 1
        assert not concl_dir_p1.exists()

        # Concluir novamente e excluir definitivamente pelo ADM remove também concluidos/proc_<id>
        client_ana.post(
            f"/processos/{p1_id}/andamento",
            data={"csrf_token": csrf_ana, "novo_status": "CONCLUIDO", "observacao": "Encerrado"},
        )
        assert len(list(concl_dir_p1.glob("*.pdf"))) == 1

        client_chefe.post(
            "/admin/modo-edicao",
            data={"csrf_token": csrf_chefe, "ativo": "1", "next_url": f"/processos/{p1_id}"},
        )
        r_del = client_chefe.post(
            f"/processos/{p1_id}/excluir",
            data={"csrf_token": csrf_chefe},
            follow_redirects=True,
        )
        assert r_del.status_code == 200
        assert conn.execute("SELECT id FROM processos WHERE id = ?", (p1_id,)).fetchone() is None
        assert not concl_dir_p1.exists()
        assert not pdfs_dir_p1.exists()


def test_somente_pdf_mais_recente_mantido_por_nup(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn: sqlite3.Connection = app.state.db

        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana_versao",
                "nome_completo": "Analista Versao",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        ana = conn.execute("SELECT id FROM usuarios WHERE username = 'ana_versao'").fetchone()
        setor = conn.execute("SELECT id FROM setores_destino WHERE ativo = 1 ORDER BY ordem ASC LIMIT 1").fetchone()
        csrf_ana = _login(client_ana, "ana_versao", "password123")

        pdf_v1 = gerar_pdf_suite_sintetico(
            nup="10051.084444/2026-04",
            assunto="PESSOAL - REQUERIMENTO",
            interessado="SERVIDOR VERSAO",
            corpo_pag2="Texto inicial da versão 1.",
        )
        client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Versão inicial protocolada",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(setor["id"]),
                "responsavel_id": str(ana["id"]),
            },
            files=[("arquivos", ("v1_doc.pdf", pdf_v1, "application/pdf"))],
            follow_redirects=True,
        )
        proc = conn.execute("SELECT id FROM processos WHERE nup = '10051.084444/2026-04'").fetchone()
        pid = int(proc["id"])
        pasta_pdfs = settings_tmp.pdfs_dir / f"proc_{pid}"
        assert len(list(pasta_pdfs.glob("*.pdf"))) == 1

        # Subir v2 com confirmacao substitui o PDF anterior tanto no banco quanto em disco
        pdf_v2 = gerar_pdf_suite_sintetico(
            nup="10051.084444/2026-04",
            assunto="PESSOAL - REQUERIMENTO",
            interessado="SERVIDOR VERSAO",
            corpo_pag2="Conteúdo atualizado exclusivo da versão 2.",
        )
        client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "confirmar_atualizacao": "1",
                "resumo_gabinete": "Atualizado para versão 2",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(setor["id"]),
                "responsavel_id": str(ana["id"]),
            },
            files=[("arquivos", ("v2_doc.pdf", pdf_v2, "application/pdf"))],
            follow_redirects=True,
        )

        arquivos_v2 = conn.execute("SELECT * FROM processo_arquivos WHERE processo_id = ?", (pid,)).fetchall()
        assert len(arquivos_v2) == 1
        assert arquivos_v2[0]["versao"] == 2
        assert arquivos_v2[0]["nome_original"] == "v2_doc.pdf"
        disco_v2 = list(pasta_pdfs.glob("*.pdf"))
        assert len(disco_v2) == 1
        assert "v2_doc.pdf" in disco_v2[0].name

        det_html = client_ana.get(f"/processos/{pid}").text
        assert "PDF atual" in det_html
        dl_v2 = client_ana.get(f"/processos/{pid}/pdf?download=1")
        assert dl_v2.status_code == 200
        assert "v2_doc.pdf" in dl_v2.headers.get("content-disposition", "")
        assert dl_v2.content.startswith(b"%PDF")

        # Concluir e receber v3 remove o PDF de data/concluidos e mantem somente a v3 em data/pdfs
        client_ana.post(
            f"/processos/{pid}/andamento",
            data={"csrf_token": csrf_ana, "novo_status": "CONCLUIDO", "observacao": "Concluido antes v3"},
        )
        pasta_concl = settings_tmp.concluidos_dir / f"proc_{pid}"
        assert len(list(pasta_concl.glob("*.pdf"))) == 1

        pdf_v3 = gerar_pdf_suite_sintetico(
            nup="10051.084444/2026-04",
            assunto="PESSOAL - REQUERIMENTO",
            interessado="SERVIDOR VERSAO",
            corpo_pag2="Retorno após conclusão na versão 3.",
        )
        client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "confirmar_atualizacao": "1",
                "resumo_gabinete": "Retorno versão 3",
                "origem_tipo": "INTERNA",
                "origem_setor_id": str(setor["id"]),
                "responsavel_id": str(ana["id"]),
            },
            files=[("arquivos", ("v3_doc.pdf", pdf_v3, "application/pdf"))],
            follow_redirects=True,
        )
        arquivos_v3 = conn.execute("SELECT * FROM processo_arquivos WHERE processo_id = ?", (pid,)).fetchall()
        assert len(arquivos_v3) == 1
        assert arquivos_v3[0]["versao"] == 3
        assert arquivos_v3[0]["nome_original"] == "v3_doc.pdf"
        assert not pasta_concl.exists() or len(list(pasta_concl.glob("*.pdf"))) == 0
        disco_v3 = list(pasta_pdfs.glob("*.pdf"))
        assert len(disco_v3) == 1
        assert "v3_doc.pdf" in disco_v3[0].name


def test_painel_contadores_mes_total_botoes_prazo_e_montserrat(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn: sqlite3.Connection = app.state.db

        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana_cnt",
                "nome_completo": "Analista Contagem",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        ana = conn.execute("SELECT id FROM usuarios WHERE username = 'ana_cnt'").fetchone()
        setor = conn.execute("SELECT id FROM setores_destino WHERE ativo = 1 ORDER BY ordem ASC LIMIT 1").fetchone()
        csrf_ana = _login(client_ana, "ana_cnt", "password123")

        # 1 HC Interna ativo, 1 Externa ativo, 1 Interna concluido no mes atual
        for idx, (nup, orig_tipo, hc_flag) in enumerate(
            [
                ("10051.085111/2026-01", "INTERNA", "1"),
                ("10051.085222/2026-02", "EXTERNA", ""),
                ("10051.085333/2026-03", "INTERNA", ""),
            ],
            start=1,
        ):
            pdf = gerar_pdf_suite_sintetico(nup=nup, assunto=f"ASSUNTO {idx}", interessado=f"INT {idx}")
            data_up = {
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": f"Processo contagem {idx}",
                "origem_tipo": orig_tipo,
                "origem_setor_id": str(setor["id"]),
                "responsavel_id": str(ana["id"]),
            }
            if hc_flag:
                data_up["eh_hc"] = "1"
            client_ana.post(
                "/triagem/upload",
                data=data_up,
                files=[("arquivos", (f"cnt_{idx}.pdf", pdf, "application/pdf"))],
                follow_redirects=True,
            )

        p_hc = conn.execute("SELECT id FROM processos WHERE nup = '10051.085111/2026-01'").fetchone()
        p_concl = conn.execute("SELECT id FROM processos WHERE nup = '10051.085333/2026-03'").fetchone()
        client_ana.post(
            f"/processos/{p_concl['id']}/andamento",
            data={"csrf_token": csrf_ana, "novo_status": "CONCLUIDO", "observacao": "Finalizado"},
        )

        # Processo historico de outro mes para distinguir entradas_mes de total_processos
        agora_antigo = agora_local().replace(year=2024, month=1, day=10).isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT INTO processos (
                nup, nup_digitos, assunto, resumo_gabinete, status,
                origem_tipo, criado_por_id, criado_em, atualizado_em
            ) VALUES (
                '10051.085999/2024-99', '10051085999202499', 'HISTORICO ANTIGO',
                'Registro de mes anterior', 'NA_FILA', 'INTERNA', 1, ?, ?
            )
            """,
            (agora_antigo, agora_antigo),
        )
        conn.commit()

        resumo = obter_resumo_painel(conn)
        assert resumo["total_processos"] == 4
        assert resumo["total_abertos"] == 3
        assert resumo["total_concluidos"] == 1
        assert resumo["entradas_mes"] == 3
        assert resumo["concluidos_mes"] == 1
        assert resumo["internas_mes"] == 2
        assert resumo["externas_mes"] == 1
        assert resumo["hc_abertos"] == 1

        painel_html = client_chefe.get("/painel").text
        assert "Resumo Geral do Sistema" in painel_html
        assert "Cadastrados no Mês" in painel_html
        assert "Total Cadastrado no Sistema" in painel_html
        assert "2 internas" in painel_html
        assert "1 externas" in painel_html

        # Botoes rapidos de prazo: apenas +3d, +5d e +10d
        triagem_html = client_ana.get("/triagem").text
        det_html = client_ana.get(f"/processos/{p_hc['id']}").text
        for html in (triagem_html, det_html):
            assert 'data-prazo-dias="3"' in html
            assert 'data-prazo-dias="5"' in html
            assert 'data-prazo-dias="10"' in html
            assert 'data-prazo-dias="2"' not in html
            assert 'data-prazo-dias="7"' not in html
            assert 'data-prazo-dias="15"' not in html

        # Fonte Montserrat servida localmente offline em /static/fonts
        css_resp = client_ana.get("/static/styles.css")
        assert css_resp.status_code == 200
        assert "@font-face" in css_resp.text
        assert "Montserrat" in css_resp.text

        for font_file in (
            "/static/fonts/montserrat-latin-wght-normal.woff2",
            "/static/fonts/montserrat-latin-ext-wght-normal.woff2",
        ):
            font_resp = client_ana.get(font_file)
            assert font_resp.status_code == 200
            assert font_resp.content[:4] == b"wOF2"
