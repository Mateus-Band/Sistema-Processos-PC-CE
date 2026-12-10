from __future__ import annotations

from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import TZ_FORTALEZA, agora_local
from sistema_policia.services.alertas import avaliar_alertas_ativos_usuario, verificar_e_disparar_alertas
from sistema_policia.web.app import create_app
from tests.conftest import extrair_csrf, gerar_pdf_suite_sintetico


def _login(client: TestClient, username: str, password: str) -> str:
    resp = client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "Sair" in resp.text
    return extrair_csrf(resp.text)


def test_semelhantes_vinculos_e_distribuicao_para_adm(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana1",
                "nome_completo": "Analista Alfa",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        conn = app.state.db
        u_ana = conn.execute("SELECT id FROM usuarios WHERE username = 'ana1'").fetchone()
        u_chefe = conn.execute("SELECT id FROM usuarios WHERE username = 'chefe'").fetchone()

        # 1. Cadastra processo base sobre adicional de insalubridade no IML
        pdf_1 = gerar_pdf_suite_sintetico(
            nup="10051.070001/2026-11",
            assunto="PESSOAL - ADICIONAL",
            interessado="SINDICATO PERITOS FICTICIO",
            corpo_pag2="Requerimento referente ao adicional de insalubridade peritos IML.",
        )
        csrf_ana = _login(client_ana, "ana1", "password123")
        # Analista tambem tem acesso total a Triagem
        r1 = client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Adicional de insalubridade para peritos lotados no IML",
                "responsavel_id": str(u_chefe["id"]),  # Distribui diretamente para o ADM!
            },
            files=[("arquivos", ("10051070001202611.pdf", pdf_1, "application/pdf"))],
            follow_redirects=True,
        )
        assert r1.status_code == 200
        p1 = conn.execute("SELECT * FROM processos WHERE nup = '10051.070001/2026-11'").fetchone()
        assert p1 is not None and p1["responsavel_id"] == u_chefe["id"]

        # Chefe vê o processo em Minha Fila
        assert "10051.070001/2026-11" in client_chefe.get("/minha-fila").text

        # 2. Novo PDF semelhante de outro NUP deve aparecer em /api/triagem/preview e /api/triagem/semelhantes
        pdf_2 = gerar_pdf_suite_sintetico(
            nup="10051.070002/2026-22",
            assunto="PESSOAL - ADICIONAL",
            interessado="DELEGACIA REGIONAL FICTICIA",
            corpo_pag2="Solicitacao de adicional de insalubridade para servidores no IML.",
        )
        prev = client_ana.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf_ana},
            files={"arquivo": ("10051070002202622.pdf", pdf_2, "application/pdf")},
        ).json()
        assert any(s["nup"] == "10051.070001/2026-11" for s in prev["semelhantes"])

        sem_api = client_ana.get(
            "/api/triagem/semelhantes",
            params={"q": "insalubridade peritos IML", "excluir_nup": "10051.070002/2026-22"},
        ).json()
        assert len(sem_api["semelhantes"]) >= 1
        assert sem_api["semelhantes"][0]["responsavel_id"] == u_chefe["id"]

        # 3. Cataloga p2 já vinculando p1 como relacionado
        r2 = client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Novo requerimento de insalubridade no IML",
                "responsavel_id": str(u_ana["id"]),
                "relacionado_ids": [str(p1["id"])],
            },
            files=[("arquivos", ("10051070002202622.pdf", pdf_2, "application/pdf"))],
            follow_redirects=True,
        )
        assert r2.status_code == 200
        p2 = conn.execute("SELECT id FROM processos WHERE nup = '10051.070002/2026-22'").fetchone()

        # Ambos os processos mostram o vínculo na ficha e permitem desvincular
        det_p1 = client_chefe.get(f"/processos/{p1['id']}")
        assert "10051.070002/2026-22" in det_p1.text
        det_p2 = client_ana.get(f"/processos/{p2['id']}")
        assert "10051.070001/2026-11" in det_p2.text

        rem = client_ana.post(
            f"/processos/{p2['id']}/relacionar/{p1['id']}/remover",
            data={"csrf_token": csrf_ana},
            follow_redirects=True,
        )
        assert rem.status_code == 200
        assert "Vínculo entre processos removido" in rem.text
        assert (
            conn.execute("SELECT COUNT(*) FROM processo_relacionados").fetchone()[0] == 0
        )

        # Vinculo manual por NUP na ficha
        vinc = client_ana.post(
            f"/processos/{p2['id']}/relacionar",
            data={"csrf_token": csrf_ana, "nup_alvo": "10051070001202611"},
            follow_redirects=True,
        )
        assert vinc.status_code == 200
        assert "10051.070001/2026-11" in vinc.text


def test_multiplos_adms_e_protecao_adm_principal(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_adm2:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        conn = app.state.db
        u_chefe = conn.execute("SELECT id, is_principal FROM usuarios WHERE username = 'chefe'").fetchone()
        assert u_chefe["is_principal"] == 1

        # Chefe cria segundo ADM e um Analista depois promovido
        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "adm2",
                "nome_completo": "Subchefe Admin",
                "papel": "ADMIN",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "serv1",
                "nome_completo": "Servidor Promovido",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        u_adm2 = conn.execute("SELECT id, is_principal FROM usuarios WHERE username = 'adm2'").fetchone()
        u_serv1 = conn.execute("SELECT id FROM usuarios WHERE username = 'serv1'").fetchone()
        assert u_adm2["is_principal"] == 0

        # Segundo ADM consegue acessar /admin/*, criar e promover usuários
        csrf_adm2 = _login(client_adm2, "adm2", "password123")
        assert client_adm2.get("/admin/usuarios").status_code == 200
        prom = client_adm2.post(
            f"/admin/usuarios/{u_serv1['id']}/papel",
            data={"csrf_token": csrf_adm2, "papel": "CATALOGADOR"},
            follow_redirects=True,
        )
        assert prom.status_code == 200
        assert conn.execute("SELECT papel FROM usuarios WHERE id = ?", (u_serv1["id"],)).fetchone()["papel"] == "CATALOGADOR"

        # Mas segundo ADM NÃO pode desativar, alterar papel nem trocar senha do ADM principal
        r_desat = client_adm2.post(
            f"/admin/usuarios/{u_chefe['id']}/ativo",
            data={"csrf_token": csrf_adm2, "ativo": "0"},
            follow_redirects=True,
        )
        assert "não pode ser desativado" in r_desat.text
        assert conn.execute("SELECT ativo FROM usuarios WHERE id = ?", (u_chefe["id"],)).fetchone()["ativo"] == 1

        r_papel = client_adm2.post(
            f"/admin/usuarios/{u_chefe['id']}/papel",
            data={"csrf_token": csrf_adm2, "papel": "ANALISTA"},
            follow_redirects=True,
        )
        assert "não pode ser alterado" in r_papel.text
        assert conn.execute("SELECT papel FROM usuarios WHERE id = ?", (u_chefe["id"],)).fetchone()["papel"] == "ADMIN"

        r_senha = client_adm2.post(
            f"/admin/usuarios/{u_chefe['id']}/senha",
            data={"csrf_token": csrf_adm2, "nova_senha": "invasor123"},
            follow_redirects=True,
        )
        assert "somente" in r_senha.text.lower() or "só pode" in r_senha.text.lower()


def test_despachos_externos_e_alertas_com_soneca(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with TestClient(app) as client_chefe, TestClient(app) as client_ana:
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana1",
                "nome_completo": "Analista Alerta",
                "papel": "ANALISTA",
                "disponibilidade": "ATIVO",
                "senha": "password123",
            },
        )
        conn = app.state.db
        u_ana = conn.execute("SELECT * FROM usuarios WHERE username = 'ana1'").fetchone()
        u_chefe = conn.execute("SELECT * FROM usuarios WHERE username = 'chefe'").fetchone()

        # Setores padrão existem + ADM cadastra novo setor
        setores_html = client_chefe.get("/admin/setores").text
        assert "Setor 1" in setores_html and "Setor 2" in setores_html
        r_setor = client_chefe.post(
            "/admin/setores",
            data={"csrf_token": csrf_chefe, "nome": "ASJUR - Assessoria Jurídica", "sigla": "ASJUR", "ordem": "5"},
            follow_redirects=True,
        )
        assert "ASJUR - Assessoria Jurídica" in r_setor.text
        s_asjur = conn.execute("SELECT id FROM setores_destino WHERE sigla = 'ASJUR'").fetchone()

        # Sobe processo com prazo em 2 dias (para testar diferença de visibilidade Analista vs ADM)
        hoje = agora_local().date()
        hoje_str = hoje.isoformat()
        em_2d = (hoje + timedelta(days=2)).isoformat()
        amanha = (hoje + timedelta(days=1)).isoformat()

        csrf_ana = _login(client_ana, "ana1", "password123")
        pdf_1 = gerar_pdf_suite_sintetico(
            nup="10051.080001/2026-44",
            assunto="CONTRATO - PARECER",
            interessado="EMPRESA TESTE",
            corpo_pag2="Contrato aguardando analise.",
        )
        client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "resumo_gabinete": "Análise contratual com prazo de 2 dias",
                "prazo_manual": em_2d,
                "responsavel_id": str(u_ana["id"]),
            },
            files=[("arquivos", ("10051080001202644.pdf", pdf_1, "application/pdf"))],
        )
        proc = conn.execute("SELECT id FROM processos WHERE nup = '10051.080001/2026-44'").fetchone()

        # Analista vê botão comprido Despachar na ficha; opção AGUARDANDO_RETORNO manual removida
        det_html = client_ana.get(f"/processos/{proc['id']}").text
        assert "Despachar para Outro Setor" in det_html
        assert '<option value="AGUARDANDO_RETORNO"' not in det_html

        # Em 2 dias do vencimento: responsável recebe alerta AVISO, mas ADM ainda NÃO recebe
        al_ana_2d = client_ana.get("/api/alertas/ativos").json()["alertas"]
        al_adm_2d = client_chefe.get("/api/alertas/ativos").json()["alertas"]
        assert len(al_ana_2d) == 1 and al_ana_2d[0]["nivel"] == "AVISO"
        assert len(al_adm_2d) == 0

        # Despacho sem anotação deve ser rejeitado
        desp_vazio = client_ana.post(
            f"/processos/{proc['id']}/despachar",
            data={"csrf_token": csrf_ana, "setor_id": str(s_asjur["id"]), "anotacao": ""},
            follow_redirects=True,
        )
        assert "obrigatória" in desp_vazio.text

        # Despacho válido para ASJUR com retorno previsto para AMANHÃ -> ADM ainda NÃO recebe alerta
        desp_amanha = client_ana.post(
            f"/processos/{proc['id']}/despachar",
            data={
                "csrf_token": csrf_ana,
                "setor_id": str(s_asjur["id"]),
                "anotacao": "Encaminhado inicialmente para retorno amanhã.",
                "prazo_retorno": amanha,
            },
            follow_redirects=True,
        )
        assert desp_amanha.status_code == 200
        assert not any(
            a["origem"] == "DESPACHO"
            for a in client_chefe.get("/api/alertas/ativos").json()["alertas"]
        )

        # Despacho atualizado para retorno HOJE -> status AGUARDANDO_RETORNO e ADM passa a receber alerta CRÍTICO!
        desp_ok = client_ana.post(
            f"/processos/{proc['id']}/despachar",
            data={
                "csrf_token": csrf_ana,
                "setor_id": str(s_asjur["id"]),
                "anotacao": "Encaminhado para parecer jurídico conclusivo da ASJUR.",
                "prazo_retorno": hoje_str,
            },
            follow_redirects=True,
        )
        assert desp_ok.status_code == 200
        assert conn.execute("SELECT status FROM processos WHERE id = ?", (proc["id"],)).fetchone()["status"] == "AGUARDANDO_RETORNO"

        # Nova aba Despachos exibe o processo em trânsito
        aba_desp = client_ana.get("/despachos")
        assert aba_desp.status_code == 200
        assert "10051.080001/2026-44" in aba_desp.text
        assert "ASJUR - Assessoria Jurídica" in aba_desp.text

        al_adm_ret = client_chefe.get("/api/alertas/ativos").json()["alertas"]
        assert any(a["origem"] == "DESPACHO" and a["nivel"] == "CRITICO" for a in al_adm_ret)

        # Soneca exige comentário >= 5 caracteres
        son_erro = client_ana.post(
            "/api/alertas/soneca",
            headers={"X-CSRF-Token": csrf_ana},
            json={
                "processo_id": proc["id"],
                "origem": "DESPACHO",
                "opcao_soneca": "2h",
                "comentario": "ok",
            },
        )
        assert son_erro.status_code == 400

        # Soneca válida registra na auditoria e oculta o alerta para o usuário até adiado_ate
        desp_row = conn.execute("SELECT id FROM despachos_externos WHERE processo_id = ?", (proc["id"],)).fetchone()
        son_ok = client_ana.post(
            "/api/alertas/soneca",
            headers={"X-CSRF-Token": csrf_ana},
            json={
                "processo_id": proc["id"],
                "origem": "DESPACHO",
                "despacho_id": desp_row["id"],
                "opcao_soneca": "2h",
                "comentario": "Cobrei o parecer na ASJUR por telefone, aguardando minuta hoje.",
            },
        )
        assert son_ok.status_code == 200 and son_ok.json()["ok"] is True
        assert not any(
            a["origem"] == "DESPACHO"
            for a in client_ana.get("/api/alertas/ativos").json()["alertas"]
        )
        aud = conn.execute(
            "SELECT * FROM auditoria WHERE processo_id = ? AND acao = 'ATUALIZACAO_PRAZO'",
            (proc["id"],),
        ).fetchone()
        assert aud is not None and "ASJUR" in aud["resumo"]

        # Após expirar soneca (+3h), verificar_e_disparar_alertas volta a disparar alerta
        agora_mais_3h = agora_local() + timedelta(hours=3)
        qtd = verificar_e_disparar_alertas(conn, settings_tmp, broker=app.state.broker, agora=agora_mais_3h)
        assert qtd >= 1
        assert len(avaliar_alertas_ativos_usuario(conn, dict(u_ana), agora=agora_mais_3h)) >= 1

        # 1) Retorno manual pela aba Despachos volta status do processo para EM_ANALISE
        ret_man = client_ana.post(
            f"/despachos/{desp_row['id']}/retorno",
            data={
                "csrf_token": csrf_ana,
                "observacao_retorno": "Parecer devolvido pela ASJUR.",
                "next_url": "/despachos",
            },
            follow_redirects=True,
        )
        assert ret_man.status_code == 200
        assert conn.execute("SELECT status FROM processos WHERE id = ?", (proc["id"],)).fetchone()["status"] == "EM_ANALISE"
        assert conn.execute("SELECT status FROM despachos_externos WHERE id = ?", (desp_row["id"],)).fetchone()["status"] == "RETORNADO"

        # 2) Novo despacho -> retorno automático ao confirmar PDF atualizado na Triagem
        client_ana.post(
            f"/processos/{proc['id']}/despachar",
            data={
                "csrf_token": csrf_ana,
                "setor_id": str(s_asjur["id"]),
                "anotacao": "Reenviado para ciência final.",
                "prazo_retorno": amanha,
            },
        )
        assert conn.execute("SELECT status FROM processos WHERE id = ?", (proc["id"],)).fetchone()["status"] == "AGUARDANDO_RETORNO"

        pdf_v2 = gerar_pdf_suite_sintetico(
            nup="10051.080001/2026-44",
            assunto="CONTRATO - PARECER",
            interessado="EMPRESA TESTE",
            corpo_pag2="Despacho final assinado pela ASJUR no retorno.",
        )
        client_ana.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_ana,
                "modo": "unitario",
                "confirmar_atualizacao": "1",
                "resumo_gabinete": "Análise contratual com prazo de 2 dias",
            },
            files=[("arquivos", ("10051080001202644_v2.pdf", pdf_v2, "application/pdf"))],
        )
        assert conn.execute("SELECT status FROM processos WHERE id = ?", (proc["id"],)).fetchone()["status"] == "EM_ANALISE"
        assert conn.execute("SELECT COUNT(*) FROM despachos_externos WHERE processo_id = ? AND status = 'EM_TRANSITO'", (proc["id"],)).fetchone()[0] == 0

        # Concluir processo zera todos os alertas pendentes dele
        client_ana.post(
            f"/processos/{proc['id']}/andamento",
            data={"csrf_token": csrf_ana, "novo_status": "CONCLUIDO", "observacao": "Concluído."},
        )
        assert client_ana.get("/api/alertas/ativos").json()["alertas"] == []
        assert client_chefe.get("/api/alertas/ativos").json()["alertas"] == []
