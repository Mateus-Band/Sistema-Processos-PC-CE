from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import agora_local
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


def test_busca_avancada_bm25_snippets_filtros_e_rbac(settings_tmp: Settings):
    app = create_app(settings_tmp)
    with (
        TestClient(app) as client_adm,
        TestClient(app) as client_tri,
        TestClient(app) as client_a1,
        TestClient(app) as client_a2,
    ):
        csrf_adm = _login(client_adm, "chefe", "chefe_password_123")
        for uname, nome, papel in [
            ("triadora", "Catalogação", "CATALOGADOR"),
            ("ana1", "Analista Um", "ANALISTA"),
            ("ana2", "Analista Dois", "ANALISTA"),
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
        u_a2 = conn.execute("SELECT id FROM usuarios WHERE username = 'ana2'").fetchone()
        et_jud = conn.execute("SELECT id FROM etiquetas WHERE nome = 'Judicial / MP'").fetchone()
        et_saude = conn.execute("SELECT id FROM etiquetas WHERE nome = 'Readaptação / Saúde'").fetchone()

        csrf_tri = _login(client_tri, "triadora", "password123")

        hoje = agora_local().date()
        ontem_iso = (hoje - timedelta(days=1)).isoformat()
        em_2d_iso = (hoje + timedelta(days=2)).isoformat()

        # Processo A: termo 'sindicancia' aparece apenas na pagina 2 do PDF; atribuido a ana1; prazo vencido ontem
        pdf_a = gerar_pdf_suite_sintetico(
            nup="10051.010001/2026-01",
            assunto="DIVERSOS",
            interessado="INTERESSADO A",
            corpo_pag2="Anexo cita sindicancia administrativa preliminar em rodape.",
        )
        client_tri.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_tri,
                "modo": "unitario",
                "resumo_gabinete": "Solicitação de diárias para viagem operacional",
                "etiqueta_ids": [str(et_saude["id"])],
                "prazo_manual": ontem_iso,
                "responsavel_id": str(u_a1["id"]),
            },
            files=[("arquivos", ("10051010001202601.pdf", pdf_a, "application/pdf"))],
        )

        # Processo B: termo 'sindicancia' aparece no RESUMO DO GABINETE (peso BM25 bem maior!) e com <script> para testar escape XSS; atribuido a ana2; prazo em 2 dias
        pdf_b = gerar_pdf_suite_sintetico(
            nup="10051.041782/2026-32",
            assunto="JUDICIAL - INTIMAÇÃO",
            interessado="MINISTERIO PUBLICO",
            corpo_pag2="Oficio tratando de apuracao funcional.",
        )
        client_tri.post(
            "/triagem/upload",
            data={
                "csrf_token": csrf_tri,
                "modo": "unitario",
                "resumo_gabinete": "Instauração de sindicancia <script>alert(1)</script> por requisição MP",
                "etiqueta_ids": [str(et_jud["id"])],
                "prazo_manual": em_2d_iso,
                "responsavel_id": str(u_a2["id"]),
            },
            files=[("arquivos", ("10051041782202632.pdf", pdf_b, "application/pdf"))],
        )

        # 1. Relevancia BM25: buscar 'sindicancia' deve retornar Processo B (no resumo) ANTES de Processo A (no texto PDF)
        cat_rel = client_adm.get("/catalogo?q=sindicancia&ordem=relevancia")
        assert cat_rel.status_code == 200
        pos_b = cat_rel.text.find("10051.041782/2026-32")
        pos_a = cat_rel.text.find("10051.010001/2026-01")
        assert 0 <= pos_b < pos_a

        # 2. Snippet seguro contra XSS: <mark> presente e <script> escapado
        assert "<mark>" in cat_rel.text
        assert "<script>alert(1)</script>" not in cat_rel.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in cat_rel.text

        # 3. Busca parcial por trecho do NUP ('041782') encontra o processo B em primeiro
        api_nup = client_adm.get("/api/busca-rapida?q=041782")
        assert api_nup.status_code == 200
        res_nup = api_nup.json()["resultados"]
        assert len(res_nup) == 1
        assert res_nup[0]["nup"] == "10051.041782/2026-32"
        assert res_nup[0]["match_campo"] == "NUP"

        # 4. Filtros combinados no Catalogo: etiqueta, vencidos, 3d, periodo=hoje e ordem=recentes
        cat_jud = client_adm.get(f"/catalogo?etiqueta_id={et_jud['id']}")
        assert "10051.041782/2026-32" in cat_jud.text
        assert "10051.010001/2026-01" not in cat_jud.text

        cat_venc = client_adm.get("/catalogo?prazo_filtro=vencidos")
        assert "10051.010001/2026-01" in cat_venc.text
        assert "10051.041782/2026-32" not in cat_venc.text

        cat_3d = client_adm.get("/catalogo?prazo_filtro=3d")
        assert "10051.041782/2026-32" in cat_3d.text
        assert "10051.010001/2026-01" not in cat_3d.text

        cat_hoje = client_adm.get("/catalogo?periodo=hoje&ordem=recentes")
        assert cat_hoje.status_code == 200
        assert "10051.041782/2026-32" in cat_hoje.text

        # 5. API /api/busca-rapida dá acesso operacional total à equipe e bloqueia apenas /admin/*
        _login(client_a1, "ana1", "password123")
        api_a1 = client_a1.get("/api/busca-rapida?q=sindicancia")
        assert api_a1.status_code == 200
        nups_a1 = [r["nup"] for r in api_a1.json()["resultados"]]
        assert "10051.010001/2026-01" in nups_a1
        assert "10051.041782/2026-32" in nups_a1
        assert client_a1.get("/admin/etiquetas").status_code == 403

        # 6. Indicador de produtividade na triagem + barra visual de carga no painel
        tri_html = client_tri.get("/triagem").text
        assert "distribuídos hoje" in tri_html
        painel_html = client_adm.get("/painel").text
        assert "load-bar" in painel_html
        assert "Atrasado há 1d" in painel_html
