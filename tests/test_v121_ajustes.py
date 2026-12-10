from __future__ import annotations

from datetime import timedelta
import sqlite3

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import agora_local, connect_db, init_db
from sistema_policia.services.alertas import registrar_soneca_alerta, verificar_e_disparar_alertas
from sistema_policia.services.notificacoes import (
    criar_notificacao,
    limpar_notificacoes_lidas_antigas,
    marcar_lida,
    marcar_todas_lidas,
)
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


def test_migracao_lida_em_em_banco_legado(tmp_path):
    db_path = tmp_path / "legado.db"
    conn = connect_db(db_path)
    try:
        init_db(conn)
        conn.executescript(
            """
            DROP TABLE notificacoes;
            CREATE TABLE notificacoes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
                processo_id INTEGER REFERENCES processos(id) ON DELETE CASCADE,
                tipo TEXT NOT NULL,
                titulo TEXT NOT NULL,
                mensagem TEXT NOT NULL,
                lida INTEGER NOT NULL DEFAULT 0,
                criado_em TEXT NOT NULL
            );
            """
        )
        cols_antes = {str(r[1]) for r in conn.execute("PRAGMA table_info(notificacoes)").fetchall()}
        assert "lida_em" not in cols_antes

        init_db(conn)
        init_db(conn)  # Verifica idempotencia
        cols_depois = {str(r[1]) for r in conn.execute("PRAGMA table_info(notificacoes)").fetchall()}
        assert {"nivel", "requer_acao", "lida_em"}.issubset(cols_depois)
    finally:
        conn.close()


def test_notificacoes_lida_em_limpeza_automatica_e_manual(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn: sqlite3.Connection = app.state.db

        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana_notif",
                "nome_completo": "Analista Notif",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        csrf_ana = _login(client_ana, "ana_notif", "password123")
        chefe_id = int(conn.execute("SELECT id FROM usuarios WHERE username = 'chefe'").fetchone()["id"])
        ana_id = int(conn.execute("SELECT id FROM usuarios WHERE username = 'ana_notif'").fetchone()["id"])

        # Cria um processo para testar limpeza de lida via soneca
        pdf = gerar_pdf_suite_sintetico(
            nup="10051.093333/2026-03",
            assunto="TESTE NOTIFICACOES",
            interessado="SERVIDOR NOTIF",
        )
        agora = agora_local()
        hoje_dt = agora.date()
        amanha_dt = hoje_dt + timedelta(days=1)
        client_chefe.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_chefe,
                "modo": "unitario",
                "resumo_gabinete": "Processo para testar soneca e lida_em",
                "prazo_manual": hoje_dt.strftime("%d/%m/%Y"),
                "responsavel_id": str(ana_id),
            },
            files=[("arquivos", ("10051093333202603.pdf", pdf, "application/pdf"))],
        )
        proc = conn.execute("SELECT id FROM processos WHERE nup = '10051.093333/2026-03'").fetchone()
        proc_id = int(proc["id"])

        # 1. Verifica preenchimento de lida_em em marcar_lida, marcar_todas_lidas e registrar_soneca_alerta
        n1 = criar_notificacao(
            conn,
            settings_tmp,
            usuario_id=ana_id,
            processo_id=proc_id,
            tipo="ATRIBUICAO",
            titulo="N1",
            mensagem="Msg 1",
        )
        n2 = criar_notificacao(
            conn,
            settings_tmp,
            usuario_id=ana_id,
            processo_id=proc_id,
            tipo="ATRIBUICAO",
            titulo="N2",
            mensagem="Msg 2",
        )
        n_alerta = criar_notificacao(
            conn,
            settings_tmp,
            usuario_id=ana_id,
            processo_id=proc_id,
            tipo="ALERTA_PRAZO",
            titulo="Alerta",
            mensagem="Vence hoje",
            nivel="CRITICO",
            requer_acao=True,
        )
        n_unread = criar_notificacao(
            conn,
            settings_tmp,
            usuario_id=ana_id,
            processo_id=proc_id,
            tipo="ATRIBUICAO",
            titulo="Nao Lida Ontem",
            mensagem="Fica intacta",
        )
        conn.commit()

        marcar_lida(conn, ana_id, n1)
        row_n1 = conn.execute("SELECT lida, lida_em FROM notificacoes WHERE id = ?", (n1,)).fetchone()
        assert row_n1["lida"] == 1 and row_n1["lida_em"]

        registrar_soneca_alerta(
            conn,
            usuario={"id": ana_id, "username": "ana_notif", "nome_completo": "Analista Notif"},
            processo_id=proc_id,
            origem="PROCESSO",
            opcao_soneca="2h",
            comentario="Já em elaboração no setor",
            agora=agora,
        )
        row_alerta = conn.execute("SELECT lida, lida_em FROM notificacoes WHERE id = ?", (n_alerta,)).fetchone()
        assert row_alerta["lida"] == 1 and row_alerta["lida_em"]

        # Cria uma notificacao antiga ainda nao lida, uma antiga já lida sem lida_em (legada),
        # e marca n2 como lida e depois recua lida_em para ontem.
        n_legada = criar_notificacao(
            conn,
            settings_tmp,
            usuario_id=chefe_id,
            processo_id=None,
            tipo="INFO",
            titulo="Legada lida ontem",
            mensagem="Sem lida_em",
        )
        conn.commit()
        ontem_iso = (agora - timedelta(days=1)).isoformat()
        conn.execute(
            "UPDATE notificacoes SET lida = 1, lida_em = NULL, criado_em = ? WHERE id = ?",
            (ontem_iso, n_legada),
        )
        conn.execute("UPDATE notificacoes SET criado_em = ? WHERE id = ?", (ontem_iso, n_unread))
        marcar_todas_lidas(conn, ana_id)
        # Deixa n_unread como nao lida antiga (deve sobreviver a limpeza automatica)
        conn.execute("UPDATE notificacoes SET lida = 0, lida_em = NULL WHERE id = ?", (n_unread,))
        conn.execute("UPDATE notificacoes SET lida_em = ? WHERE id = ?", (ontem_iso, n2))
        conn.commit()

        # 2. Limpeza automatica no ciclo de verificar_e_disparar_alertas remove legada (criado_em < hoje) e n2 (lida_em < hoje),
        # preservando n1/n_alerta (lida_em de hoje) e n_unread (lida = 0 mesmo sendo de ontem).
        verificar_e_disparar_alertas(conn, settings_tmp, agora=agora)
        restantes = {int(r["id"]) for r in conn.execute("SELECT id FROM notificacoes").fetchall()}
        assert n_legada not in restantes
        assert n2 not in restantes
        assert n1 in restantes
        assert n_alerta in restantes
        assert n_unread in restantes

        # 3. Limpeza automatica ao abrir GET /notificacoes (simulando passagem para amanha ou lida de ontem)
        conn.execute("UPDATE notificacoes SET lida_em = ? WHERE id = ?", (ontem_iso, n_alerta))
        conn.commit()
        page_html = client_ana.get("/notificacoes").text
        assert "/notificacoes/limpar-lidas" in page_html
        assert "Limpar lidas" in page_html
        assert conn.execute("SELECT id FROM notificacoes WHERE id = ?", (n_alerta,)).fetchone() is None
        # Limpeza explícita com data futura remove inclusive as lidas de hoje, mantendo n_unread
        limpar_notificacoes_lidas_antigas(conn, hoje=amanha_dt.isoformat())
        assert conn.execute("SELECT id FROM notificacoes WHERE id = ?", (n1,)).fetchone() is None
        assert conn.execute("SELECT id FROM notificacoes WHERE id = ?", (n_unread,)).fetchone() is not None

        # 4. Botao / rota manual POST /notificacoes/limpar-lidas remove apenas lidas do proprio usuario
        n_ana_lida = criar_notificacao(
            conn,
            settings_tmp,
            usuario_id=ana_id,
            processo_id=None,
            tipo="INFO",
            titulo="Lida agora",
            mensagem="Deve ser removida no clique manual",
        )
        n_chefe_lida = criar_notificacao(
            conn,
            settings_tmp,
            usuario_id=chefe_id,
            processo_id=None,
            tipo="INFO",
            titulo="Chefe lida",
            mensagem="Nao pode ser removida pela analista",
        )
        conn.commit()
        marcar_lida(conn, ana_id, n_ana_lida)
        marcar_lida(conn, chefe_id, n_chefe_lida)

        r_limpar = client_ana.post(
            "/notificacoes/limpar-lidas",
            data={"csrf_token": csrf_ana},
            follow_redirects=True,
        )
        assert r_limpar.status_code == 200
        assert "1 notificação(ões) lida(s) removida(s)." in r_limpar.text
        assert conn.execute("SELECT id FROM notificacoes WHERE id = ?", (n_ana_lida,)).fetchone() is None
        assert conn.execute("SELECT id FROM notificacoes WHERE id = ?", (n_unread,)).fetchone() is not None
        assert conn.execute("SELECT id FROM notificacoes WHERE id = ?", (n_chefe_lida,)).fetchone() is not None

        # Segunda chamada sem lidas informa mensagem apropriada
        r_limpar_vazio = client_ana.post(
            "/notificacoes/limpar-lidas",
            data={"csrf_token": csrf_ana},
            follow_redirects=True,
        )
        assert "Nenhuma notificação lida para limpar." in r_limpar_vazio.text
