from __future__ import annotations

from fastapi import Form, Request
from fastapi.responses import RedirectResponse

from sistema_policia.security import (
    criar_sessao,
    revogar_sessao,
    verify_password,
)
from sistema_policia.services.usuarios import redefinir_senha
from sistema_policia.web.deps import (
    COOKIE_ADMIN_EDIT,
    COOKIE_SESSION,
    exigir_usuario,
    get_db,
    get_settings,
    obter_usuario_atual,
    redirect_com_flash,
    render,
    validar_csrf,
)


def destino_inicial(usuario: dict) -> str:
    if int(usuario.get("precisa_trocar_senha") or 0) == 1:
        return "/minha-conta"
    papel = usuario.get("papel")
    if papel == "ADMIN":
        return "/painel"
    if papel == "CATALOGADOR":
        return "/triagem"
    return "/minha-fila"


from fastapi import APIRouter

router = APIRouter()


@router.get("/login")
def login_page(request: Request):
    usuario = obter_usuario_atual(request)
    if usuario:
        return RedirectResponse(url=destino_inicial(usuario), status_code=303)
    return render(request, "login.html", {"erro": None})


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    conn = get_db(request)
    settings = get_settings(request)
    login_norm = username.strip().lower()
    ip_cliente = request.client.host if request.client else "desconhecido"
    limiter = getattr(request.app.state, "login_limiter", None)

    if limiter is not None:
        espera = limiter.verificar_bloqueio(ip_cliente, login_norm)
        if espera > 0:
            return render(
                request,
                "login.html",
                {"erro": f"Muitas tentativas de login falhas. Aguarde {espera} segundos para tentar novamente."},
                status_code=429,
                headers={"Retry-After": str(espera)},
            )

    row = conn.execute(
        "SELECT * FROM usuarios WHERE username = ?",
        (login_norm,),
    ).fetchone()

    if row is None or not row["ativo"] or not verify_password(password, row["senha_hash"]):
        if limiter is not None:
            limiter.registrar_falha(ip_cliente, login_norm)
        return render(
            request,
            "login.html",
            {"erro": "Usuário ou senha inválidos (ou conta desativada)."},
            status_code=401,
        )

    if limiter is not None:
        limiter.limpar_sucesso(ip_cliente, login_norm)

    raw_token, _ = criar_sessao(conn, int(row["id"]), settings.session_ttl_hours)
    usuario = dict(row)
    resp = RedirectResponse(url=destino_inicial(usuario), status_code=303)
    resp.set_cookie(
        COOKIE_SESSION,
        raw_token,
        max_age=settings.session_ttl_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    resp.delete_cookie(COOKIE_ADMIN_EDIT)
    return resp


@router.post("/logout")
def logout_submit(request: Request, csrf_token: str = Form(...)):
    usuario = exigir_usuario(request, permitir_troca_pendente=True)
    validar_csrf(usuario, csrf_token)
    revogar_sessao(get_db(request), request.cookies.get(COOKIE_SESSION))
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(COOKIE_SESSION)
    resp.delete_cookie(COOKIE_ADMIN_EDIT)
    return resp


@router.get("/minha-conta")
def minha_conta_page(request: Request):
    usuario = exigir_usuario(request, permitir_troca_pendente=True)
    return render(request, "minha_conta.html", {"usuario": usuario})


@router.post("/minha-conta/senha")
def alterar_propria_senha(
    request: Request,
    csrf_token: str = Form(...),
    senha_atual: str = Form(...),
    nova_senha: str = Form(...),
    confirmar_senha: str = Form(...),
):
    usuario = exigir_usuario(request, permitir_troca_pendente=True)
    validar_csrf(usuario, csrf_token)
    conn = get_db(request)
    row = conn.execute("SELECT senha_hash FROM usuarios WHERE id = ?", (usuario["id"],)).fetchone()
    if row is None or not verify_password(senha_atual, row["senha_hash"]):
        return redirect_com_flash("/minha-conta", "erro", "Senha atual incorreta.")
    if nova_senha != confirmar_senha:
        return redirect_com_flash("/minha-conta", "erro", "A confirmação da nova senha não confere.")
    try:
        redefinir_senha(
            conn,
            int(usuario["id"]),
            nova_senha,
            ator_id=int(usuario["id"]),
            manter_token_hash=str(usuario["token_hash"]),
        )
    except ValueError as exc:
        return redirect_com_flash("/minha-conta", "erro", str(exc))
    return redirect_com_flash("/minha-conta", "sucesso", "Senha atualizada com sucesso.")
