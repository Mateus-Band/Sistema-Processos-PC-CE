from __future__ import annotations

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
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


def test_modo_consulta_e_edicao_do_admin(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_adm, TestClient(app) as client_tri:
        # Login inicial do ADMIN abre sempre no Modo Consulta (limpo)
        csrf_adm = _login(client_adm, "chefe", "chefe_password_123")
        painel_consulta = client_adm.get("/painel")
        assert painel_consulta.status_code == 200
        assert "Modo Edição" in painel_consulta.text
        assert 'href="/admin/usuarios"' not in painel_consulta.text
        assert 'href="/admin/etiquetas"' not in painel_consulta.text
        assert 'name="disponibilidade"' not in painel_consulta.text

        # Ativa Modo Edição -> libera menus completos e controles de edição
        ativar_resp = client_adm.post(
            "/admin/modo-edicao",
            data={"csrf_token": csrf_adm, "ativo": "1", "next_url": "/painel"},
            follow_redirects=True,
        )
        assert ativar_resp.status_code == 200
        assert "Modo Edição ativo" in ativar_resp.text
        assert 'href="/admin/usuarios"' in ativar_resp.text
        assert 'href="/admin/etiquetas"' in ativar_resp.text
        assert 'href="/triagem"' in ativar_resp.text

        # Cria triadora e analista enquanto em Modo Edição
        for uname, nome, papel in [
            ("triadora", "Catalogação", "CATALOGADOR"),
            ("ana1", "Analista Um", "ANALISTA"),
        ]:
            r = client_adm.post(
                "/admin/usuarios",
                data={
                    "csrf_token": csrf_adm,
                    "username": uname,
                    "nome_completo": nome,
                    "papel": papel,
                    "disponibilidade": "ATIVO",
                    "senha": "password123",
                },
                follow_redirects=True,
            )
            assert r.status_code == 200

        # Cadastra um processo via triadora para checar ficha no Modo Consulta vs Edição
        csrf_tri = _login(client_tri, "triadora", "password123")
        conn = app.state.db
        u_a1 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana1'").fetchone()
        pdf = gerar_pdf_suite_sintetico(
            nup="10051.044444/2026-01",
            assunto="PESSOAL - FERIAS",
            interessado="SERVIDOR TESTE",
        )
        client_tri.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_tri,
                "modo": "unitario",
                "resumo_gabinete": "Solicitação de férias anuais",
                "responsavel_id": str(u_a1["id"]),
            },
            files=[("arquivos", ("10051044444202601.pdf", pdf, "application/pdf"))],
            follow_redirects=True,
        )
        proc = conn.execute("SELECT id FROM processos WHERE nup = '10051.044444/2026-01'").fetchone()

        # Em Modo Edição, ficha do processo exibe formulários de edição/reatribuição
        det_ed = client_adm.get(f"/processos/{proc['id']}")
        assert det_ed.status_code == 200
        assert "Atualizar Atribuição" in det_ed.text
        assert "Salvar Andamento" in det_ed.text

        # Sair da edição -> volta ao Modo Consulta limpo
        sair_ed = client_adm.post(
            "/admin/modo-edicao",
            data={"csrf_token": csrf_adm, "ativo": "0", "next_url": f"/processos/{proc['id']}"},
            follow_redirects=True,
        )
        assert sair_ed.status_code == 200
        assert "Atualizar Atribuição" not in sair_ed.text
        assert "Salvar Andamento" not in sair_ed.text
        assert "Ativar Modo Edição" in sair_ed.text

        # Novo login também inicia limpo no Modo Consulta
        client_adm.post(
            "/admin/modo-edicao",
            data={"csrf_token": csrf_adm, "ativo": "1", "next_url": "/painel"},
        )
        client_adm.post("/logout", data={"csrf_token": csrf_adm})
        _login(client_adm, "chefe", "chefe_password_123")
        assert 'href="/admin/usuarios"' not in client_adm.get("/painel").text


def test_confirmacao_atualizacao_processo_ja_catalogado(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_adm, TestClient(app) as client_tri, TestClient(app) as client_a1:
        csrf_adm = _login(client_adm, "chefe", "chefe_password_123")
        for uname, nome, papel in [
            ("triadora", "Catalogação", "CATALOGADOR"),
            ("ana1", "Analista Um", "ANALISTA"),
        ]:
            client_adm.post(
                "/admin/usuarios",
                data={
                    "csrf_token": csrf_adm,
                    "username": uname,
                    "nome_completo": nome,
                    "papel": papel,
                    "disponibilidade": "ATIVO",
                    "senha": "password123",
                },
            )

        conn = app.state.db
        u_a1 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana1'").fetchone()
        csrf_tri = _login(client_tri, "triadora", "password123")

        pdf_v1 = gerar_pdf_suite_sintetico(
            nup="10051.055555/2026-12",
            assunto="JUDICIAL - INTIMAÇÃO",
            interessado="MP CEARÁ",
            corpo_pag2="Documento inicial protocolado no gabinete.",
        )
        client_tri.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_tri,
                "modo": "unitario",
                "resumo_gabinete": "Intimação MP inicial",
                "responsavel_id": str(u_a1["id"]),
            },
            files=[("arquivos", ("10051055555202612.pdf", pdf_v1, "application/pdf"))],
            follow_redirects=True,
        )
        proc = conn.execute("SELECT * FROM processos WHERE nup = '10051.055555/2026-12'").fetchone()
        assert proc is not None

        # Analista coloca processo EM_ANALISE
        csrf_a1 = _login(client_a1, "ana1", "password123")
        client_a1.post(
            f"/processos/{proc['id']}/andamento",
            data={"csrf_token": csrf_a1, "novo_status": "EM_ANALISE", "observacao": "Analisando"},
        )

        # 1. Preview deve sinalizar ja_catalogado=True com status e versão
        pdf_v2 = gerar_pdf_suite_sintetico(
            nup="10051.055555/2026-12",
            assunto="JUDICIAL - INTIMAÇÃO",
            interessado="MP CEARÁ",
            corpo_pag2="Documento crescido no Suite com parecer complementar pagina 18.",
        )
        prev = client_tri.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf_tri},
            files={"arquivo": ("10051055555202612_v2.pdf", pdf_v2, "application/pdf")},
        ).json()
        assert prev["ja_catalogado"] is True
        assert prev["status_atual"] == "EM_ANALISE"
        assert prev["versao_atual"] == 1
        assert prev["responsavel_atual_nome"] == "Analista Um"

        # 2. Subir PDF repetido sem confirmação retém como pendente e NÃO altera processo nem versão
        up_sem_conf = client_tri.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri, "modo": "lote"},
            files=[("arquivos", ("10051055555202612_v2.pdf", pdf_v2, "application/pdf"))],
            follow_redirects=True,
        )
        assert up_sem_conf.status_code == 200
        assert "já está catalogado. Deseja atualizar as informações?" in up_sem_conf.text
        assert "Sim, atualizar" in up_sem_conf.text
        assert "Cancelar" in up_sem_conf.text
        assert conn.execute("SELECT COUNT(*) FROM processo_arquivos WHERE processo_id = ?", (proc["id"],)).fetchone()[0] == 1

        pend = conn.execute("SELECT * FROM atualizacoes_pendentes WHERE processo_id = ?", (proc["id"],)).fetchone()
        assert pend is not None
        temp_file = settings_tmp.pendentes_dir / pend["caminho_temp"]
        assert temp_file.exists()

        # 3. Clicar em Cancelar descarta atualização e arquivo temporário sem tocar no processo
        canc_resp = client_tri.post(
            f"/triagem/pendentes/{pend['id']}/cancelar",
            data={"csrf_token": csrf_tri},
            follow_redirects=True,
        )
        assert canc_resp.status_code == 200
        assert "Atualização cancelada" in canc_resp.text
        assert not temp_file.exists()
        assert conn.execute("SELECT COUNT(*) FROM processo_arquivos WHERE processo_id = ?", (proc["id"],)).fetchone()[0] == 1
        assert conn.execute("SELECT qtd_entradas FROM processos WHERE id = ?", (proc["id"],)).fetchone()[0] == 1

        # 4. Subir novamente e confirmar 'Sim, atualizar' mantém com Analista Um (EM_ANALISE) e cria v2 + notificação + FTS
        client_tri.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri, "modo": "lote"},
            files=[("arquivos", ("10051055555202612_v2.pdf", pdf_v2, "application/pdf"))],
        )
        pend2 = conn.execute("SELECT id FROM atualizacoes_pendentes WHERE processo_id = ?", (proc["id"],)).fetchone()
        conf_resp = client_tri.post(
            f"/triagem/pendentes/{pend2['id']}/confirmar",
            data={"csrf_token": csrf_tri},
            follow_redirects=True,
        )
        assert conf_resp.status_code == 200
        assert "mantendo com o analista atual" in conf_resp.text

        proc_atual = conn.execute("SELECT * FROM processos WHERE id = ?", (proc["id"],)).fetchone()
        assert proc_atual["status"] == "EM_ANALISE"
        assert proc_atual["responsavel_id"] == u_a1["id"]
        assert proc_atual["qtd_entradas"] == 2
        arquivos_proc = conn.execute(
            "SELECT * FROM processo_arquivos WHERE processo_id = ?",
            (proc["id"],),
        ).fetchall()
        assert len(arquivos_proc) == 1
        assert arquivos_proc[0]["versao"] == 2

        # Busca encontra termo novo da v2 e Analista Um recebeu notificação de PDF atualizado
        assert "10051.055555/2026-12" in client_a1.get("/catalogo?q=complementar").text
        notif = conn.execute(
            "SELECT * FROM notificacoes WHERE usuario_id = ? AND tipo = 'PDF_ATUALIZADO'",
            (u_a1["id"],),
        ).fetchone()
        assert notif is not None

        # 5. Confirmação direta via modo unitário (confirmar_atualizacao=1) em processo CONCLUIDO reabre para triagem
        client_a1.post(
            f"/processos/{proc['id']}/andamento",
            data={"csrf_token": csrf_a1, "novo_status": "CONCLUIDO", "observacao": "Fim"},
        )
        pdf_v3 = gerar_pdf_suite_sintetico(
            nup="10051.055555/2026-12",
            assunto="JUDICIAL - INTIMAÇÃO",
            interessado="MP CEARÁ",
            corpo_pag2="Novo despacho após conclusão.",
        )
        unit_conf = client_tri.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_tri,
                "modo": "unitario",
                "confirmar_atualizacao": "1",
                "resumo_gabinete": "Intimação MP inicial",
            },
            files=[("arquivos", ("10051055555202612_v3.pdf", pdf_v3, "application/pdf"))],
            follow_redirects=True,
        )
        assert unit_conf.status_code == 200
        proc_v3 = conn.execute("SELECT * FROM processos WHERE id = ?", (proc["id"],)).fetchone()
        assert proc_v3["status"] == "AGUARDANDO_DISTRIBUICAO"
        assert proc_v3["foi_retorno"] == 1
        assert proc_v3["ultimo_responsavel_id"] == u_a1["id"]
        assert proc_v3["qtd_entradas"] == 3
