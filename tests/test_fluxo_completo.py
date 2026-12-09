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

    with TestClient(app) as client_chefe, TestClient(app) as client_triadora, TestClient(app) as client_a1, TestClient(app) as client_a2:
        # 1. Cabeçalhos de segurança + zero CDN externo na página de login
        login_get = client_chefe.get("/login")
        assert login_get.status_code == 200
        assert "default-src 'self'" in login_get.headers.get("content-security-policy", "")
        assert "unpkg.com" not in login_get.text
        assert "fonts.googleapis.com" not in login_get.text

        # 2. Login do Chefe (ADMIN) e criação da equipe (1 triadora + 3 analistas, sendo 1 em férias)
        csrf_chefe = _login(client_chefe, "chefe", "chefe_password_123")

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

        usuarios_para_criar = [
            ("triadora", "Maria Triagem", "TRIADOR", "ATIVO", "triagem123"),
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

        # 3. Login da Triadora e upload em lote (1 normal + 1 urgente)
        csrf_tri = _login(client_triadora, "triadora", "triagem123")
        pdf_normal = gerar_pdf_suite_sintetico(
            nup="10051.011111/2026-10",
            assunto="PESSOAL - READAPTAÇÃO FUNCIONAL",
            interessado="SERVIDOR FICTÍCIO UM",
            prioridade="Normal",
            nivel_acesso="Restrito",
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
            data={"csrf_token": csrf_tri},
            files=[
                ("arquivos", ("10051011111202610.pdf", pdf_normal, "application/pdf")),
                ("arquivos", ("10051022222202620.pdf", pdf_urgente, "application/pdf")),
            ],
            follow_redirects=True,
        )
        assert up_resp.status_code == 200
        assert "2 PDF(s) processado(s)" in up_resp.text

        # Verifica IDs criados e sugestão de menor carga ignorando ana3 (FERIAS)
        conn = app.state.db
        p_norm = conn.execute("SELECT id FROM processos WHERE nup = '10051.011111/2026-10'").fetchone()
        p_urg = conn.execute("SELECT id FROM processos WHERE nup = '10051.022222/2026-20'").fetchone()
        u_a1 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana1'").fetchone()
        u_a2 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana2'").fetchone()
        u_a3 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana3'").fetchone()
        assert p_norm and p_urg and u_a1 and u_a2 and u_a3

        carga = listar_carga_analistas(conn)
        sugerido = sugerir_analista_menor_carga(carga)
        assert sugerido in (u_a1["id"], u_a2["id"])
        assert sugerido != u_a3["id"]

        # 4. Triadora distribui processo normal para ana1 e processo urgente também para ana1
        for pid, prazo_val, obs_val in [
            (p_norm["id"], "2026-12-20", "Analisar pedido de readaptação."),
            (p_urg["id"], "2026-12-10", "Fura-fila judicial!"),
        ]:
            d_resp = client_triadora.post(
                f"/triagem/processos/{pid}/distribuir",
                data={
                    "csrf_token": csrf_tri,
                    "responsavel_id": str(u_a1["id"]),
                    "prioridade": "URGENTE" if pid == p_urg["id"] else "NORMAL",
                    "prazo": prazo_val,
                    "observacao": obs_val,
                },
                follow_redirects=True,
            )
            assert d_resp.status_code == 200
            assert "distribuído para Analista Alfa" in d_resp.text

        # 5. Analista 1 acessa Minha Fila: URGENTE deve aparecer ANTES do NORMAL (fura-fila)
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

        # 6. RBAC: Analista 2 NÃO pode ver ficha nem PDF Restrito atribuído apenas ao Analista 1
        _login(client_a2, "ana2", "analista123")
        assert client_a2.get(f"/processos/{p_norm['id']}").status_code == 403
        assert client_a2.get(f"/processos/{p_norm['id']}/pdf").status_code == 403
        cat_a2 = client_a2.get("/catalogo?q=readaptacao")
        assert cat_a2.status_code == 200
        assert "10051.011111/2026-10" not in cat_a2.text

        # 7. Busca FTS5 sem acentos e busca por NUP pontuado (sem syntax error) no perfil do Analista 1 / Chefe
        cat_sem_acento = client_a1.get("/catalogo?q=readaptacao")
        assert cat_sem_acento.status_code == 200
        assert "10051.011111/2026-10" in cat_sem_acento.text

        cat_nup_pontuado = client_chefe.get("/catalogo?q=10051.011111/2026-10")
        assert cat_nup_pontuado.status_code == 200
        assert "10051.011111/2026-10" in cat_nup_pontuado.text

        # 8. Analista 1 atualiza andamento para CONCLUIDO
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

        # 9. Retorno de NUP: Triadora sobe nova versão do mesmo NUP (v2)
        pdf_normal_v2 = gerar_pdf_suite_sintetico(
            nup="10051.011111/2026-10",
            assunto="PESSOAL - READAPTAÇÃO FUNCIONAL",
            interessado="SERVIDOR FICTÍCIO UM",
            prioridade="Normal",
            nivel_acesso="Restrito",
            corpo_pag2="Retorno da ASJUR com parecer jurídico favorável.",
        )
        ret_resp = client_triadora.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri},
            files=[("arquivos", ("10051011111202610_v2.pdf", pdf_normal_v2, "application/pdf"))],
            follow_redirects=True,
        )
        assert ret_resp.status_code == 200
        assert "1 retorno(s) de NUP" in ret_resp.text
        assert "Retorno de NUP (2ª entrada no gabinete)" in ret_resp.text
        assert "Selecionar Analista Alfa" in ret_resp.text

        # Chefe reatribui o processo retornado para Analista Beta (ana2)
        reatrib_resp = client_chefe.post(
            f"/processos/{p_norm['id']}/atribuir",
            data={
                "csrf_token": csrf_chefe,
                "responsavel_id": str(u_a2["id"]),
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

        # 10. Chefe gera e baixa backup consistente (.tar.gz) contendo sistema.db e pdfs/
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

        # 11. Healthz, API sugestão, arquivo inválido e desativação de usuário revogando sessão
        assert client_chefe.get("/healthz").json() == {"status": "ok"}
        sug_resp = client_triadora.get("/api/triagem/sugerir")
        assert sug_resp.status_code == 200 and sug_resp.json()["sugerido_id"] is not None

        invalido_resp = client_triadora.post(
            "/triagem/upload",
            data={"csrf_token": csrf_tri},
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
