from __future__ import annotations

import io
import tarfile

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.services.processos import (
    listar_carga_analistas,
    sugerir_analista_menor_carga,
)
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


def test_fluxo_completo_gabinete_pcce(settings_tmp: Settings):
    app = create_app(settings_tmp)

    with (
        TestClient(app) as client_chefe,
        TestClient(app) as client_triadora,
        TestClient(app) as client_a1,
        TestClient(app) as client_a2,
    ):
        # 1. Cabeçalhos de segurança + zero CDN externo na página de login
        login_get = client_chefe.get("/login")
        assert login_get.status_code == 200
        assert "default-src 'self'" in login_get.headers.get("content-security-policy", "")
        assert "blob:" in login_get.headers.get("content-security-policy", "")
        assert "unpkg.com" not in login_get.text
        assert "fonts.googleapis.com" not in login_get.text

        # 2. Login do Chefe (ADMIN) e verificação de acesso amplo (inclusive Triagem, Etiquetas, Setores e Minha Fila)
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")
        for rota_adm in ("/painel", "/triagem", "/despachos", "/minha-fila", "/catalogo", "/admin/etiquetas", "/admin/setores", "/admin/usuarios", "/admin/auditoria"):
            assert client_chefe.get(rota_adm).status_code == 200

        # Proteção CSRF deve bloquear POST sem token válido
        resp_sem_csrf = client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": "invalido",
                "username": "x",
                "nome_completo": "X",
                "papel": "ANALISTA",
                "senha": "password123",
            },
        )
        assert resp_sem_csrf.status_code == 403

        # Chefe cria etiqueta personalizada pela interface web
        r_et = client_chefe.post(
            "/admin/etiquetas",
            data={"csrf_token": csrf_chefe, "nome": "Requisitório MP", "cor": "#b91c1c", "ordem": "5"},
            follow_redirects=True,
        )
        assert r_et.status_code == 200
        assert "Requisitório MP" in r_et.text

        usuarios_para_criar = [
            ("catalogador1", "Maria Catalogação", "CATALOGADOR", "ATIVO", "triagem123"),
            ("ana1", "Analista Alfa", "ANALISTA", "ATIVO", "analista123"),
            ("ana2", "Analista Beta", "ANALISTA", "ATIVO", "analista123"),
            ("ana3", "Analista Gama (Férias)", "ANALISTA", "FERIAS", "analista123"),
        ]
        for uname, nome, papel, disp, pwd in usuarios_para_criar:
            r = client_chefe.post(
                "/admin/usuarios",
                data={
                    "csrf_token": csrf_chefe,
                    "username": uname,
                    "nome_completo": nome,
                    "email": f"{uname}@pcce.local",
                    "papel": papel,
                    "disponibilidade": disp,
                    "senha": pwd,
                },
                follow_redirects=True,
            )
            assert r.status_code == 200
            assert nome in r.text

        conn = app.state.db
        et_outros = conn.execute("SELECT id FROM etiquetas WHERE lower(nome) = 'outros'").fetchone()
        et_mp = conn.execute("SELECT id FROM etiquetas WHERE nome = 'Requisitório MP'").fetchone()
        u_a1 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana1'").fetchone()
        u_a2 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana2'").fetchone()
        u_a3 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana3'").fetchone()
        assert et_outros and et_mp and u_a1 and u_a2 and u_a3

        # 3. Catalogadora testa preview instantâneo + entrada unitária obrigatória com prazo manual sobreposto
        csrf_tri = _login(client_triadora, "catalogador1", "triagem123")
        pdf_unitario = gerar_pdf_suite_sintetico(
            nup="10051.033333/2026-30",
            assunto="JUDICIAL - CITAÇÃO / INTIMAÇÃO / NOTIFICAÇÃO",
            interessado="MINISTÉRIO PÚBLICO FICTÍCIO",
            prioridade="Normal",
            nivel_acesso="Restrito",
            prazo_capa="30/12/2026 (15 dias)",
            corpo_pag2="Trata-se de requisição de informações funcionais com prazo judicial.",
        )

        prev_resp = client_triadora.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf_tri},
            files={"arquivo": ("10051033333202630.pdf", pdf_unitario, "application/pdf")},
        )
        assert prev_resp.status_code == 200
        prev_json = prev_resp.json()
        assert prev_json["nup"] == "10051.033333/2026-30"
        assert prev_json["prazo_sugerido"] == "2026-12-30"
        assert prev_json["trecho_sugerido"].startswith("Trata-se de requisição")
        assert prev_json["foi_retorno"] is False

        # Entrada unitária sem resumo deve ser bloqueada
        unit_sem_resumo = client_triadora.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri, "modo": "unitario", "resumo_gabinete": ""},
            files=[("arquivos", ("10051033333202630.pdf", pdf_unitario, "application/pdf"))],
            follow_redirects=True,
        )
        assert unit_sem_resumo.status_code == 200
        assert "obrigatório preencher o Resumo" in unit_sem_resumo.text

        # Entrada unitária válida em 1 passo (sobrescreve prazo da capa + marca etiqueta Outros com texto customizado)
        unit_ok = client_triadora.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_tri,
                "modo": "unitario",
                "resumo_gabinete": "Intimação MP requerendo escala da delegacia regional.",
                "etiqueta_ids": [str(et_mp["id"]), str(et_outros["id"])],
                "etiqueta_outros_texto": "Delegacia Regional Sobral",
                "prazo_manual": "2026-12-18",
                "responsavel_id": str(u_a1["id"]),
            },
            files=[("arquivos", ("10051033333202630.pdf", pdf_unitario, "application/pdf"))],
            follow_redirects=True,
        )
        assert unit_ok.status_code == 200
        assert "1 PDF(s) processado(s)" in unit_ok.text
        p_unit = conn.execute("SELECT * FROM processos WHERE nup = '10051.033333/2026-30'").fetchone()
        assert p_unit["prazo"] == "2026-12-18"
        assert p_unit["status"] == "NA_FILA"
        assert p_unit["etiqueta_outros_texto"] == "Delegacia Regional Sobral"

        # 4. Upload em lote (1 normal + 1 urgente) entra como 'Pendente de resumo'
        pdf_normal = gerar_pdf_suite_sintetico(
            nup="10051.011111/2026-10",
            assunto="PESSOAL - READAPTAÇÃO FUNCIONAL",
            interessado="SERVIDOR FICTÍCIO UM",
            prioridade="Normal",
            nivel_acesso="Restrito",
            prazo_capa="28/12/2026",
            corpo_pag2="Solicita readaptação funcional conforme laudo médico.",
        )
        pdf_urgente = gerar_pdf_suite_sintetico(
            nup="10051.022222/2026-20",
            assunto="OFÍCIO JUDICIAL - CUMPRIMENTO IMEDIATO",
            interessado="JUIZADO FICTÍCIO",
            prioridade="Urgente",
            nivel_acesso="Sigiloso",
            corpo_pag2="Determinação urgente com prazo exíguo.",
        )

        up_resp = client_triadora.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri, "modo": "lote"},
            files=[
                ("arquivos", ("10051011111202610.pdf", pdf_normal, "application/pdf")),
                ("arquivos", ("10051022222202620.pdf", pdf_urgente, "application/pdf")),
            ],
            follow_redirects=True,
        )
        assert up_resp.status_code == 200
        assert "2 PDF(s) processado(s)" in up_resp.text
        assert "Pendente de resumo" in up_resp.text

        p_norm = conn.execute("SELECT id, prazo FROM processos WHERE nup = '10051.011111/2026-10'").fetchone()
        p_urg = conn.execute("SELECT id FROM processos WHERE nup = '10051.022222/2026-20'").fetchone()
        assert p_norm and p_urg
        # Captação automática de prazo funcionou no lote
        assert p_norm["prazo"] == "2026-12-28"

        # Tentar distribuir item do lote sem resumo deve bloquear e manter AGUARDANDO_DISTRIBUICAO
        bloqueio_resp = client_triadora.post(
            f"/triagem/processos/{p_norm['id']}/distribuir",
            data={
                "csrf_token": csrf_tri,
                "responsavel_id": str(u_a1["id"]),
                "resumo_gabinete": "",
            },
            follow_redirects=True,
        )
        assert bloqueio_resp.status_code == 200
        assert "obrigatório preencher o Resumo" in bloqueio_resp.text
        assert (
            conn.execute("SELECT status FROM processos WHERE id = ?", (p_norm["id"],)).fetchone()["status"]
            == "AGUARDANDO_DISTRIBUICAO"
        )

        # Sugestão de menor carga ignora ana3 (FERIAS) e prioriza quem tem menor carga (ana2)
        carga = listar_carga_analistas(conn)
        sugerido = sugerir_analista_menor_carga(carga)
        assert sugerido == u_a2["id"]
        assert sugerido != u_a3["id"]

        # 5. Triadora distribui processo normal e urgente para ana1 com resumos preenchidos
        for pid, resumo_txt, prazo_val, obs_val in [
            (p_norm["id"], "Pedido de readaptação funcional com laudo anexo", "2026-12-20", "Analisar laudo."),
            (p_urg["id"], "Determinação judicial urgente para resposta ao juízo", "2026-12-10", "Fura-fila judicial!"),
        ]:
            d_resp = client_triadora.post(
                f"/triagem/processos/{pid}/distribuir",
                data={
                    "csrf_token": csrf_tri,
                    "responsavel_id": str(u_a1["id"]),
                    "resumo_gabinete": resumo_txt,
                    "etiqueta_ids": [str(et_mp["id"])],
                    "prioridade": "URGENTE" if pid == p_urg["id"] else "NORMAL",
                    "prazo": prazo_val,
                    "observacao": obs_val,
                },
                follow_redirects=True,
            )
            assert d_resp.status_code == 200
            assert "distribuído para Analista Alfa" in d_resp.text

        # 6. Analista 1 acessa Minha Fila: URGENTE deve aparecer ANTES do NORMAL (fura-fila)
        csrf_a1 = _login(client_a1, "ana1", "analista123")
        fila_a1 = client_a1.get("/minha-fila")
        assert fila_a1.status_code == 200
        pos_urg = fila_a1.text.find("10051.022222/2026-20")
        pos_norm = fila_a1.text.find("10051.011111/2026-10")
        assert 0 <= pos_urg < pos_norm

        # Notificações e stream SSE para ana1
        notif_resp = client_a1.get("/notificacoes")
        assert notif_resp.status_code == 200
        assert "10051.011111/2026-10" in notif_resp.text
        sse_resp = client_a1.get("/api/notificacoes/stream?once=1")
        assert sse_resp.status_code == 200
        assert "event: ping" in sse_resp.text

        # 7. Acesso operacional unificado vs bloqueio administrativo:
        # Analista 2 acessa catálogo e ficha de qualquer processo, mas NÃO acessa gestão ADM (/admin/*)
        csrf_a2 = _login(client_a2, "ana2", "analista123")
        assert client_a2.get(f"/processos/{p_norm['id']}").status_code == 200
        assert client_a2.get(f"/processos/{p_norm['id']}/pdf").status_code == 200
        cat_a2 = client_a2.get("/catalogo?q=readaptacao")
        assert cat_a2.status_code == 200
        assert "10051.011111/2026-10" in cat_a2.text
        assert client_a2.get("/admin/usuarios").status_code == 403
        assert client_a2.get("/admin/setores").status_code == 403
        assert client_triadora.get("/admin/usuarios").status_code == 403
        assert client_a2.post(
            f"/painel/analistas/{u_a1['id']}/disponibilidade",
            data={"csrf_token": csrf_a2, "disponibilidade": "FERIAS"},
        ).status_code == 403

        # 8. Busca FTS5 por resumo, etiqueta Outros customizada, sem acentos e por NUP pontuado
        assert "10051.011111/2026-10" in client_a1.get("/catalogo?q=readaptacao").text
        assert "10051.033333/2026-30" in client_chefe.get("/catalogo?q=Sobral").text
        assert "10051.011111/2026-10" in client_chefe.get("/catalogo?q=10051.011111/2026-10").text

        # 9. Analista 1 atualiza andamento para CONCLUIDO
        and_resp = client_a1.post(
            f"/processos/{p_norm['id']}/andamento",
            data={
                "csrf_token": csrf_a1,
                "novo_status": "CONCLUIDO",
                "observacao": "Despacho concluído e enviado à ASJUR.",
            },
            follow_redirects=True,
        )
        assert and_resp.status_code == 200
        assert "Concluído" in and_resp.text

        # 10. Retorno de NUP: preview reconhece retorno e upload em lote preserva resumo anterior
        pdf_normal_v2 = gerar_pdf_suite_sintetico(
            nup="10051.011111/2026-10",
            assunto="PESSOAL - READAPTAÇÃO FUNCIONAL",
            interessado="SERVIDOR FICTÍCIO UM",
            prioridade="Normal",
            nivel_acesso="Restrito",
            corpo_pag2="Retorno da ASJUR com parecer jurídico favorável.",
        )
        prev_ret = client_triadora.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf_tri},
            files={"arquivo": ("10051011111202610_v2.pdf", pdf_normal_v2, "application/pdf")},
        ).json()
        assert prev_ret["foi_retorno"] is True
        assert prev_ret["qtd_entradas"] == 2
        assert prev_ret["ultimo_responsavel_id"] == u_a1["id"]

        ret_pendente_resp = client_triadora.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri, "modo": "lote"},
            files=[("arquivos", ("10051011111202610_v2.pdf", pdf_normal_v2, "application/pdf"))],
            follow_redirects=True,
        )
        assert ret_pendente_resp.status_code == 200
        assert "aguardando confirmação" in ret_pendente_resp.text
        pend_row = conn.execute(
            "SELECT id FROM atualizacoes_pendentes WHERE processo_id = ? ORDER BY id DESC LIMIT 1",
            (p_norm["id"],),
        ).fetchone()
        assert pend_row is not None

        ret_resp = client_triadora.post(
            f"/triagem/pendentes/{pend_row['id']}/confirmar",
            data={"csrf_token": csrf_tri},
            follow_redirects=True,
        )
        assert ret_resp.status_code == 200
        assert "movido para triagem como retorno" in ret_resp.text
        assert "Retorno de NUP (2ª entrada no gabinete)" in ret_resp.text
        assert "Selecionar Analista Alfa" in ret_resp.text

        # Chefe reatribui o processo retornado para Analista Beta (ana2)
        reatrib_resp = client_chefe.post(
            f"/processos/{p_norm['id']}/atribuir",
            data={
                "csrf_token": csrf_chefe,
                "responsavel_id": str(u_a2["id"]),
                "resumo_gabinete": "Pedido de readaptação funcional com parecer ASJUR",
                "atualizar_etiquetas": "1",
                "etiqueta_ids": [str(et_mp["id"])],
                "prioridade": "ALTA",
                "prazo": "2026-12-22",
                "observacao": "Redirecionado pela chefia após retorno da ASJUR.",
            },
            follow_redirects=True,
        )
        assert reatrib_resp.status_code == 200
        assert "Analista Beta" in reatrib_resp.text

        # Agora Analista 2 passa a ter acesso ao PDF v2 e Analista 1 mantém acesso ao histórico
        pdf_get = client_a2.get(f"/processos/{p_norm['id']}/pdf")
        assert pdf_get.status_code == 200
        assert pdf_get.content.startswith(b"%PDF-")
        assert client_a1.get(f"/processos/{p_norm['id']}").status_code == 200

        # 11. Chefe gera e baixa backup consistente (.tar.gz) contendo sistema.db e pdfs/
        bkp_resp = client_chefe.post(
            "/admin/backup",
            data={"csrf_token": csrf_chefe},
        )
        assert bkp_resp.status_code == 200
        assert bkp_resp.headers.get("content-type") in ("application/gzip", "application/x-gzip")
        with tarfile.open(fileobj=io.BytesIO(bkp_resp.content), mode="r:gz") as tar:
            nomes = tar.getnames()
            assert "sistema.db" in nomes
            assert any(n.startswith("pdfs/") for n in nomes)

        # 12. Healthz, API sugestão, arquivo inválido e desativação de usuário revogando sessão
        assert client_chefe.get("/healthz").json() == {"status": "ok"}
        sug_resp = client_triadora.get("/api/triagem/sugerir")
        assert sug_resp.status_code == 200 and sug_resp.json()["sugerido_id"] is not None

        invalido_resp = client_triadora.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri, "modo": "lote"},
            files=[("arquivos", ("lixo.pdf", b"nao e pdf", "application/pdf"))],
            follow_redirects=True,
        )
        assert invalido_resp.status_code == 200
        assert "com erro" in invalido_resp.text

        desat_resp = client_chefe.post(
            f"/admin/usuarios/{u_a2['id']}/ativo",
            data={"csrf_token": csrf_chefe, "ativo": "0"},
            follow_redirects=True,
        )
        assert desat_resp.status_code == 200
        assert client_a2.get("/minha-fila", follow_redirects=False).status_code == 303
