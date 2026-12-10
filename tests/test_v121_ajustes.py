from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import agora_local
from sistema_policia.services.processos import listar_carga_analistas, sugerir_analista_menor_carga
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


def test_etiqueta_excluir_datas_br_sugestao_sem_chefe_descarte_e_exclusao_adm(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn = app.state.db

        # 1. Sugerir nunca deve recomendar o chefe (ADM), mesmo se não houver analistas ou chefe tiver carga 0
        assert sugerir_analista_menor_carga(listar_carga_analistas(conn)) is None
        assert client_chefe.get("/api/triagem/sugerir").json()["sugerido_id"] is None

        # Cria um analista com carga 1 enquanto chefe continua com 0 processos -> sugestao ainda escolhe analista!
        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana1",
                "nome_completo": "Analista Unico",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        u_ana = conn.execute("SELECT id FROM usuarios WHERE username = 'ana1'").fetchone()

        # 2. Excluir etiqueta personalizada + protecao para 'Outros'
        r_et = client_chefe.post(
            "/admin/etiquetas",
            data={"csrf_token": csrf_chefe, "nome": "Temporaria Excluir", "cor": "#0f766e", "ordem": "10"},
            follow_redirects=True,
        )
        assert "Temporaria Excluir" in r_et.text
        et_temp = conn.execute("SELECT id FROM etiquetas WHERE nome = 'Temporaria Excluir'").fetchone()
        et_outros = conn.execute("SELECT id FROM etiquetas WHERE lower(nome) = 'outros'").fetchone()

        # Bloqueia exclusao de 'Outros'
        r_del_outros = client_chefe.post(
            f"/admin/etiquetas/{et_outros['id']}/excluir",
            data={"csrf_token": csrf_chefe},
            follow_redirects=True,
        )
        assert "não pode ser removida" in r_del_outros.text

        # Exclui etiqueta personalizada
        r_del_et = client_chefe.post(
            f"/admin/etiquetas/{et_temp['id']}/excluir",
            data={"csrf_token": csrf_chefe},
            follow_redirects=True,
        )
        assert "removida" in r_del_et.text
        assert conn.execute("SELECT id FROM etiquetas WHERE id = ?", (et_temp["id"],)).fetchone() is None

        # 3. Datas em formato brasileiro (dd/mm/aaaa) em Triagem Unitaria, Despacho e Catalogo
        csrf_ana = _login(client_ana, "ana1", "password123")
        hoje = agora_local().date()
        amanha = hoje + timedelta(days=1)
        hoje_br = hoje.strftime("%d/%m/%Y")
        amanha_br = amanha.strftime("%d/%m/%Y")

        pdf_1 = gerar_pdf_suite_sintetico(
            nup="10051.091111/2026-01",
            assunto="PESSOAL - DATAS BR",
            interessado="SERVIDOR BR",
            corpo_pag2="Processo para testar entrada com data brasileira.",
        )
        r_unit = client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Teste prazo brasileiro na entrada unitária",
                "prazo_manual": amanha_br,
                "responsavel_id": str(u_ana["id"]),
            },
            files=[("arquivos", ("10051091111202601.pdf", pdf_1, "application/pdf"))],
            follow_redirects=True,
        )
        assert r_unit.status_code == 200
        p1 = conn.execute("SELECT * FROM processos WHERE nup = '10051.091111/2026-01'").fetchone()
        assert p1 is not None and p1["prazo"] == amanha.isoformat()

        # Mesmo com analista tendo 1 aberto e chefe tendo 0, sugestao NAO recomenda chefe
        assert sugerir_analista_menor_carga(listar_carga_analistas(conn)) == u_ana["id"]

        # Ficha do processo exibe input em dd/mm/aaaa (e nao type="date" cru com ISO)
        det_html = client_ana.get(f"/processos/{p1['id']}").text
        assert f'value="{amanha_br}"' in det_html
        assert 'placeholder="dd/mm/aaaa"' in det_html

        # Despacho aceita prazo_retorno em dd/mm/aaaa
        setor1 = conn.execute("SELECT id FROM setores_destino WHERE nome = 'Setor 1'").fetchone()
        r_desp = client_ana.post(
            f"/processos/{p1['id']}/despachar",
            data={
                "csrf_token": csrf_ana,
                "setor_id": str(setor1["id"]),
                "anotacao": "Teste de prazo de retorno em formato brasileiro.",
                "prazo_retorno": amanha_br,
            },
            follow_redirects=True,
        )
        assert r_desp.status_code == 200
        desp_row = conn.execute("SELECT prazo_retorno FROM despachos_externos WHERE processo_id = ?", (p1["id"],)).fetchone()
        assert desp_row["prazo_retorno"] == amanha.isoformat()

        # Filtro de catalogo aceita data_inicio e data_fim em dd/mm/aaaa e preserva dd/mm/aaaa no HTML
        cat_br = client_ana.get(f"/catalogo?data_inicio={hoje_br}&data_fim={hoje_br}")
        assert cat_br.status_code == 200
        assert "10051.091111/2026-01" in cat_br.text
        assert f'value="{hoje_br}"' in cat_br.text

        # 4. Alerta do ADM dispara apenas para HOJE ou ATRASADO (nao para amanha)
        assert not any(
            a["processo_id"] == p1["id"]
            for a in client_chefe.get("/api/alertas/ativos").json()["alertas"]
        )
        # Reatribui prazo do processo p1 para HOJE -> agora ADM passa a receber alerta!
        client_ana.post(
            f"/processos/{p1['id']}/atribuir",
            data={
                "csrf_token": csrf_ana,
                "responsavel_id": str(u_ana["id"]),
                "resumo_gabinete": "Teste prazo para hoje",
                "prazo": hoje_br,
            },
        )
        assert any(
            a["processo_id"] == p1["id"] and a["origem"] == "PROCESSO"
            for a in client_chefe.get("/api/alertas/ativos").json()["alertas"]
        )

        # 5. Descartar PDF da fila de triagem (enviado por engano)
        pdf_lote = gerar_pdf_suite_sintetico(
            nup="10051.092222/2026-02",
            assunto="ENGANO - TRIAGEM",
            interessado="TESTE DESCARTE",
        )
        client_ana.post(
            "/triagem/upload",
            data={"csrf_token": csrf_ana, "modo": "lote"},
            files=[("arquivos", ("10051092222202602.pdf", pdf_lote, "application/pdf"))],
        )
        p_engano = conn.execute("SELECT id FROM processos WHERE nup = '10051.092222/2026-02'").fetchone()
        assert p_engano is not None
        pasta_engano = settings_tmp.pdfs_dir / f"proc_{p_engano['id']}"
        assert pasta_engano.exists()

        # Triagem mostra botao Descartar PDF da Fila e POST remove processo + arquivos
        assert "Descartar PDF da Fila" in client_ana.get(f"/triagem?processo_id={p_engano['id']}").text
        r_desc = client_ana.post(
            f"/triagem/processos/{p_engano['id']}/descartar",
            data={"csrf_token": csrf_ana},
            follow_redirects=True,
        )
        assert "cancelado e removido da fila" in r_desc.text
        assert conn.execute("SELECT id FROM processos WHERE id = ?", (p_engano["id"],)).fetchone() is None
        assert not pasta_engano.exists()

        # 6. Exclusao definitiva de processo pelo ADM (com Modo Edicao) e bloqueio para nao-ADM
        pasta_p1 = settings_tmp.pdfs_dir / f"proc_{p1['id']}"
        assert pasta_p1.exists()

        # Analista nao pode excluir processo tramitado
        assert (
            client_ana.post(
                f"/processos/{p1['id']}/excluir",
                data={"csrf_token": csrf_ana},
            ).status_code
            == 403
        )

        # Sem Modo Edicao ADM nao ve botao Excluir Processo; com Modo Edicao ve e exclui
        assert "Excluir Processo do Sistema" not in client_chefe.get(f"/processos/{p1['id']}").text
        client_chefe.post(
            "/admin/modo-edicao",
            data={"csrf_token": csrf_chefe, "ativo": "1", "next_url": f"/processos/{p1['id']}"},
        )
        assert "Excluir Processo do Sistema" in client_chefe.get(f"/processos/{p1['id']}").text

        r_exc = client_chefe.post(
            f"/processos/{p1['id']}/excluir",
            data={"csrf_token": csrf_chefe},
            follow_redirects=True,
        )
        assert "excluído definitivamente do sistema" in r_exc.text
        assert conn.execute("SELECT id FROM processos WHERE id = ?", (p1["id"],)).fetchone() is None
        assert not pasta_p1.exists()
