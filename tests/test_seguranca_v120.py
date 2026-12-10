from __future__ import annotations

import threading
from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient

from sistema_policia.config import Settings
from sistema_policia.db import connect_db
from sistema_policia.services.processos import _resolver_caminho_pendente, obter_arquivo_processo
from sistema_policia.services.usuarios import criar_usuario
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


def test_conexao_sqlite_por_requisicao_e_concorrencia(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        admin_username="chefe",
        admin_initial_password="chefe_password_123",
        alert_check_interval_seconds=0,
        force_password_change_first_login=False,
    )
    app = create_app(cfg)
    conexoes_vistas: list[int] = []

    @app.get("/_test/db-id")
    def _route_db_id(request: Request):
        from sistema_policia.web.deps import get_db

        conn = get_db(request)
        conexoes_vistas.append(id(conn))
        val = conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]
        return {"id": id(conn), "usuarios": int(val)}

    with TestClient(app) as client:
        r1 = client.get("/_test/db-id")
        r2 = client.get("/_test/db-id")
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json()["id"] != id(app.state.db)
        assert len(conexoes_vistas) == 2

        # Chamadas simultaneas em threads diferentes devem concluir sem erro de transacao/thread
        erros: list[Exception] = []

        def _worker():
            try:
                res = client.get("/_test/db-id")
                assert res.status_code == 200
            except Exception as exc:  # pragma: no cover
                erros.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert erros == []


def test_rate_limit_login_e_troca_obrigatoria_primeiro_acesso(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path / "data",
        admin_username="chefe",
        admin_initial_password="trocar123",
        alert_check_interval_seconds=0,
        login_max_attempts=5,
        login_window_seconds=900,
        login_lockout_seconds=120,
        force_password_change_first_login=True,
    )
    app = create_app(cfg)

    with TestClient(app) as client_chefe, TestClient(app) as client_ana, TestClient(app) as client_ana_2:
        # 1. Rate limit no login: 5 tentativas invalidas -> 6a retorna 429 com Retry-After
        for _ in range(5):
            r_fail = client_chefe.post(
                "/login",
                data={"username": "chefe", "password": "errada_password"},
            )
            assert r_fail.status_code == 401
        r_lock = client_chefe.post(
            "/login",
            data={"username": "chefe", "password": "trocar123"},
        )
        assert r_lock.status_code == 429
        assert "Retry-After" in r_lock.headers

        # Outro IP/usuario continua conseguindo tentar (e novo cliente limpo funciona)
        app.state.login_limiter.limpar_sucesso("testclient", "chefe")

        # 2. Primeiro login do chefe redireciona para /minha-conta e bloqueia rotas ate trocar senha
        r_login = client_chefe.post(
            "/login",
            data={"username": "chefe", "password": "trocar123"},
            follow_redirects=False,
        )
        assert r_login.status_code == 303
        assert r_login.headers["location"] == "/minha-conta"

        assert client_chefe.get("/painel", follow_redirects=False).status_code == 303
        assert client_chefe.get("/painel", follow_redirects=False).headers["location"] == "/minha-conta"
        assert client_chefe.get("/api/busca-rapida?q=teste").status_code == 403

        csrf_chefe = extrair_csrf(client_chefe.get("/minha-conta").text)

        # Senha < 8 caracteres deve ser rejeitada
        r_curta = client_chefe.post(
            "/minha-conta/senha",
            data={
                "csrf_token": csrf_chefe,
                "senha_atual": "trocar123",
                "nova_senha": "1234567",
                "confirmar_senha": "1234567",
            },
            follow_redirects=True,
        )
        assert "8 caracteres" in r_curta.text
        assert client_chefe.get("/painel", follow_redirects=False).status_code == 303

        # Senha >= 8 caracteres libera o sistema completo
        r_ok = client_chefe.post(
            "/minha-conta/senha",
            data={
                "csrf_token": csrf_chefe,
                "senha_atual": "trocar123",
                "nova_senha": "Chefe@2026Segura",
                "confirmar_senha": "Chefe@2026Segura",
            },
            follow_redirects=True,
        )
        assert "Senha atualizada com sucesso" in r_ok.text
        assert client_chefe.get("/painel").status_code == 200

        # 3. Criar usuario com senha < 8 deve falhar; com >= 8 exige troca no 1o acesso
        r_user_curta = client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana1",
                "nome_completo": "Analista Seguranca",
                "papel": "ANALISTA",
                "senha": "curta1",
            },
            follow_redirects=True,
        )
        assert "8 caracteres" in r_user_curta.text

        client_chefe.post(
            "/admin/usuarios",
            data={
                "csrf_token": csrf_chefe,
                "username": "ana1",
                "nome_completo": "Analista Seguranca",
                "papel": "ANALISTA",
                "senha": "TempUser123",
            },
            follow_redirects=True,
        )

        # Login simultaneo de ana1 em 2 sessoes -> obriga troca -> ao trocar, revoga a outra sessao!
        r_a1 = client_ana.post(
            "/login",
            data={"username": "ana1", "password": "TempUser123"},
            follow_redirects=True,
        )
        assert "Troca de senha obrigatória" in r_a1.text
        csrf_a1 = extrair_csrf(r_a1.text)

        client_ana_2.post(
            "/login",
            data={"username": "ana1", "password": "TempUser123"},
            follow_redirects=False,
        )
        assert client_ana_2.get("/minha-conta", follow_redirects=False).status_code == 200

        r_troca_a1 = client_ana.post(
            "/minha-conta/senha",
            data={
                "csrf_token": csrf_a1,
                "senha_atual": "TempUser123",
                "nova_senha": "Ana@2026NovaSenha",
                "confirmar_senha": "Ana@2026NovaSenha",
            },
            follow_redirects=True,
        )
        assert "Senha atualizada com sucesso" in r_troca_a1.text
        # Sessao atual continua logada, outra sessao foi revogada!
        assert client_ana.get("/minha-fila").status_code == 200
        assert client_ana_2.get("/minha-fila", follow_redirects=False).status_code == 303
        assert client_ana_2.get("/minha-fila", follow_redirects=False).headers["location"] == "/login"


def test_hsts_path_relativo_content_disposition_e_upload_seguro(tmp_path: Path):
    # 1. HSTS ausente quando cookie_secure=False, presente quando cookie_secure=True
    cfg_http = Settings(
        data_dir=tmp_path / "data_http",
        admin_username="chefe",
        admin_initial_password="chefe_password_123",
        cookie_secure=False,
        alert_check_interval_seconds=0,
        force_password_change_first_login=False,
    )
    with TestClient(create_app(cfg_http)) as c_http:
        resp_http = c_http.get("/healthz")
        assert "strict-transport-security" not in resp_http.headers

    cfg_https = Settings(
        data_dir=tmp_path / "data_https",
        admin_username="chefe",
        admin_initial_password="chefe_password_123",
        cookie_secure=True,
        hsts_max_age=31536000,
        alert_check_interval_seconds=0,
        force_password_change_first_login=False,
    )
    with TestClient(create_app(cfg_https)) as c_https:
        resp_https = c_https.get("/healthz")
        assert resp_https.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"

    # 2. Checagem is_relative_to bloqueando diretorio irmao com prefixo igual (/pdfs_evil vs /pdfs)
    cfg_up = Settings(
        data_dir=tmp_path / "data_up",
        admin_username="chefe",
        admin_initial_password="chefe_password_123",
        max_upload_mb=1,
        max_batch_upload_mb=2,
        max_batch_files=3,
        alert_check_interval_seconds=0,
        force_password_change_first_login=False,
    )
    app = create_app(cfg_up)
    cfg_up.ensure_dirs()
    pasta_irma = tmp_path / "data_up" / "pdfs_evil"
    pasta_irma.mkdir(parents=True, exist_ok=True)
    arq_evil = pasta_irma / "segredo.pdf"
    arq_evil.write_bytes(b"%PDF-1.4\n")

    pasta_pend_irma = tmp_path / "data_up" / "pendentes_evil"
    pasta_pend_irma.mkdir(parents=True, exist_ok=True)
    (pasta_pend_irma / "x.pdf").write_bytes(b"%PDF-1.4\n")

    with TestClient(app) as client:
        csrf = _login(client, "chefe", "chefe_password_123")
        conn = connect_db(cfg_up.db_path)
        try:
            u_id = int(conn.execute("SELECT id FROM usuarios WHERE username = 'chefe'").fetchone()["id"])
            # Cadastra PDF normal com nome contendo Unicode e aspas para testar Content-Disposition
            pdf_ok = gerar_pdf_suite_sintetico(
                nup="10051.099999/2026-88",
                assunto="ADMINISTRAÇÃO - TESTE",
                interessado="SERVIDOR UNICODE",
            )
            r_up = client.post(
                "/triagem/upload",
                data={
                    "csrf_token": csrf,
                    "modo": "unitario",
                    "resumo_gabinete": "Teste nome unicode no download",
                    "responsavel_id": str(u_id),
                },
                files=[("arquivos", ('relatório_"çãõ"\r\n.pdf', pdf_ok, "application/pdf"))],
                follow_redirects=True,
            )
            assert r_up.status_code == 200
            proc = conn.execute("SELECT id FROM processos WHERE nup = '10051.099999/2026-88'").fetchone()
            assert proc is not None

            # Download inline e attachment nao devem dar erro 500
            r_inline = client.get(f"/processos/{proc['id']}/pdf")
            assert r_inline.status_code == 200
            assert "inline" in r_inline.headers.get("content-disposition", "")

            r_att = client.get(f"/processos/{proc['id']}/pdf?download=1")
            assert r_att.status_code == 200
            assert "attachment" in r_att.headers.get("content-disposition", "")

            # Testa bloqueio de prefixo irmao em obter_arquivo_processo e _resolver_caminho_pendente
            conn.execute(
                """
                INSERT INTO processo_arquivos (
                    processo_id, versao, nome_original, caminho_relativo, sha256,
                    tamanho_bytes, num_paginas, usou_ocr, enviado_por_id, criado_em
                ) VALUES (?, 99, 'evil.pdf', '../pdfs_evil/segredo.pdf', 'abc', 10, 1, 0, ?, '2026-12-10T00:00:00-03:00')
                """,
                (proc["id"], u_id),
            )
            conn.commit()
            arq_99 = conn.execute(
                "SELECT id FROM processo_arquivos WHERE processo_id = ? AND versao = 99",
                (proc["id"],),
            ).fetchone()
            assert obter_arquivo_processo(conn, cfg_up, int(proc["id"]), arquivo_id=int(arq_99["id"])) is None

            try:
                _resolver_caminho_pendente(cfg_up, "../pendentes_evil/x.pdf")
                assert False, "Deveria rejeitar pasta irmã com prefixo semelhante"
            except ValueError:
                pass
        finally:
            conn.close()

        # Backup com prefixo irmao (/backups_evil vs /backups) deve retornar 404
        bkp_evil_dir = tmp_path / "data_up" / "backups_evil"
        bkp_evil_dir.mkdir(parents=True, exist_ok=True)
        (bkp_evil_dir / "vazado.tar.gz").write_bytes(b"123")
        assert client.get("/admin/backups/..%2Fbackups_evil%2Fvazado.tar.gz").status_code in (400, 404)

        # 3. Upload em chunks: arquivo sem %PDF-, arquivo > max_upload_mb, lote > max_batch_files
        prev_nao_pdf = client.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf},
            files={"arquivo": ("falso.pdf", b"NOT_A_PDF" * 200, "application/pdf")},
        )
        assert prev_nao_pdf.status_code == 400
        assert "%PDF-" in prev_nao_pdf.json()["erro"]

        pdf_grande = b"%PDF-1.4\n" + (b"0" * (1024 * 1024 + 1024))
        prev_grande = client.post(
            "/api/triagem/preview",
            headers={"X-CSRF-Token": csrf},
            files={"arquivo": ("gigante.pdf", pdf_grande, "application/pdf")},
        )
        assert prev_grande.status_code == 413

        # Lote acima de max_batch_files=3 deve ser rejeitado
        r_muitos = client.post(
            "/triagem/upload",
            data={"csrf_token": csrf, "modo": "lote"},
            files=[("arquivos", (f"a{i}.pdf", b"%PDF-1.4\n", "application/pdf")) for i in range(4)],
            follow_redirects=True,
        )
        assert "limite máximo de 3 arquivos" in r_muitos.text
