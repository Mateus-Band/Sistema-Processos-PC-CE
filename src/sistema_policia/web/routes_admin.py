from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse

from sistema_policia.db import criar_backup_seguro
from sistema_policia.services.despachos import (
    alternar_ativo_setor,
    atualizar_setor,
    criar_setor,
    excluir_setor,
    listar_setores,
)
from sistema_policia.services.etiquetas import (
    CORES_ETIQUETAS,
    alternar_ativo_etiqueta,
    atualizar_etiqueta,
    criar_etiqueta,
    excluir_etiqueta,
    listar_etiquetas,
)
from sistema_policia.services.processos import listar_auditoria_recente
from sistema_policia.services.usuarios import (
    alternar_ativo_usuario,
    alterar_papel_usuario,
    atualizar_disponibilidade,
    criar_usuario,
    listar_usuarios,
    redefinir_senha,
)
from sistema_policia.web.deps import (
    COOKIE_ADMIN_EDIT,
    exigir_papeis,
    get_db,
    get_settings,
    redirect_com_flash,
    render,
    set_flash,
    validar_csrf,
)

router = APIRouter()


@router.get("/admin/usuarios")
def admin_usuarios_page(request: Request):
    exigir_papeis(request, ("ADMIN",))
    usuarios = listar_usuarios(get_db(request))
    settings = get_settings(request)
    backups = sorted(settings.backups_dir.glob("backup_*.tar.gz"), reverse=True)[:10] if settings.backups_dir.exists() else []
    return render(
        request,
        "admin_usuarios.html",
        {
            "usuarios": usuarios,
            "backups": [{"nome": b.name, "tamanho_kb": round(b.stat().st_size / 1024, 1)} for b in backups],
        },
    )


@router.post("/admin/usuarios")
def admin_criar_usuario(
    request: Request,
    csrf_token: str = Form(...),
    username: str = Form(...),
    nome_completo: str = Form(...),
    email: str = Form(default=""),
    papel: str = Form(...),
    disponibilidade: str = Form(default="ATIVO"),
    senha: str = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        criar_usuario(
            get_db(request),
            username=username,
            nome_completo=nome_completo,
            email=email,
            senha=senha,
            papel=papel,
            disponibilidade=disponibilidade,
            precisa_trocar_senha=get_settings(request).force_password_change_first_login,
            ator_id=int(usuario["id"]),
        )
        return redirect_com_flash("/admin/usuarios", "sucesso", f"Usuário '{username}' criado.")
    except ValueError as exc:
        return redirect_com_flash("/admin/usuarios", "erro", str(exc))


@router.post("/admin/usuarios/{usuario_id}/disponibilidade")
def admin_usuario_disponibilidade(
    request: Request,
    usuario_id: int,
    csrf_token: str = Form(...),
    disponibilidade: str = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        atualizar_disponibilidade(
            get_db(request), usuario_id, disponibilidade, ator_id=int(usuario["id"])
        )
        return redirect_com_flash("/admin/usuarios", "sucesso", "Disponibilidade atualizada.")
    except ValueError as exc:
        return redirect_com_flash("/admin/usuarios", "erro", str(exc))


@router.post("/admin/usuarios/{usuario_id}/ativo")
def admin_usuario_ativo(
    request: Request,
    usuario_id: int,
    csrf_token: str = Form(...),
    ativo: int = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        alternar_ativo_usuario(
            get_db(request), usuario_id, ativo == 1, ator_id=int(usuario["id"])
        )
        return redirect_com_flash("/admin/usuarios", "sucesso", "Status da conta atualizado.")
    except ValueError as exc:
        return redirect_com_flash("/admin/usuarios", "erro", str(exc))


@router.post("/admin/usuarios/{usuario_id}/papel")
def admin_usuario_papel(
    request: Request,
    usuario_id: int,
    csrf_token: str = Form(...),
    papel: str = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        alterar_papel_usuario(get_db(request), usuario_id, papel, ator_id=int(usuario["id"]))
        return redirect_com_flash("/admin/usuarios", "sucesso", "Papel do usuário atualizado.")
    except ValueError as exc:
        return redirect_com_flash("/admin/usuarios", "erro", str(exc))


@router.post("/admin/usuarios/{usuario_id}/senha")
def admin_usuario_senha(
    request: Request,
    usuario_id: int,
    csrf_token: str = Form(...),
    nova_senha: str = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        redefinir_senha(
            get_db(request),
            usuario_id,
            nova_senha,
            ator_id=int(usuario["id"]),
            exigir_troca_proximo_login=get_settings(request).force_password_change_first_login,
        )
        return redirect_com_flash("/admin/usuarios", "sucesso", "Senha redefinida com sucesso.")
    except ValueError as exc:
        return redirect_com_flash("/admin/usuarios", "erro", str(exc))


@router.get("/admin/etiquetas")
def admin_etiquetas_page(request: Request):
    exigir_papeis(request, ("ADMIN",))
    etiquetas = listar_etiquetas(get_db(request), apenas_ativas=False)
    return render(
        request,
        "admin_etiquetas.html",
        {
            "etiquetas": etiquetas,
            "cores_etiquetas": CORES_ETIQUETAS,
        },
    )


@router.post("/admin/etiquetas")
def admin_criar_etiqueta(
    request: Request,
    csrf_token: str = Form(...),
    nome: str = Form(...),
    cor: str = Form(default="#1d4ed8"),
    ordem: int = Form(default=100),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        criar_etiqueta(
            get_db(request),
            nome=nome,
            cor=cor,
            ordem=ordem,
            ator_id=int(usuario["id"]),
        )
        return redirect_com_flash("/admin/etiquetas", "sucesso", f"Etiqueta '{nome.strip()}' criada.")
    except ValueError as exc:
        return redirect_com_flash("/admin/etiquetas", "erro", str(exc))


@router.post("/admin/etiquetas/{etiqueta_id}/editar")
def admin_editar_etiqueta(
    request: Request,
    etiqueta_id: int,
    csrf_token: str = Form(...),
    nome: str = Form(...),
    cor: str = Form(default="#1d4ed8"),
    ordem: int = Form(default=100),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        atualizar_etiqueta(
            get_db(request),
            etiqueta_id,
            nome=nome,
            cor=cor,
            ordem=ordem,
            ator_id=int(usuario["id"]),
        )
        return redirect_com_flash("/admin/etiquetas", "sucesso", "Etiqueta atualizada.")
    except ValueError as exc:
        return redirect_com_flash("/admin/etiquetas", "erro", str(exc))


@router.post("/admin/etiquetas/{etiqueta_id}/ativo")
def admin_etiqueta_ativo(
    request: Request,
    etiqueta_id: int,
    csrf_token: str = Form(...),
    ativo: int = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        alternar_ativo_etiqueta(
            get_db(request), etiqueta_id, ativo == 1, ator_id=int(usuario["id"])
        )
        return redirect_com_flash("/admin/etiquetas", "sucesso", "Status da etiqueta atualizado.")
    except ValueError as exc:
        return redirect_com_flash("/admin/etiquetas", "erro", str(exc))


@router.post("/admin/etiquetas/{etiqueta_id}/excluir")
def admin_excluir_etiqueta(
    request: Request,
    etiqueta_id: int,
    csrf_token: str = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        nome = excluir_etiqueta(get_db(request), etiqueta_id, ator_id=int(usuario["id"]))
        return redirect_com_flash("/admin/etiquetas", "sucesso", f"Etiqueta '{nome}' removida.")
    except ValueError as exc:
        return redirect_com_flash("/admin/etiquetas", "erro", str(exc))


@router.get("/admin/setores")
def admin_setores_page(request: Request):
    exigir_papeis(request, ("ADMIN",))
    setores = listar_setores(get_db(request), apenas_ativos=False)
    return render(request, "admin_setores.html", {"setores": setores})


@router.post("/admin/setores")
def admin_criar_setor(
    request: Request,
    csrf_token: str = Form(...),
    nome: str = Form(...),
    sigla: str = Form(default=""),
    ordem: int = Form(default=100),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        criar_setor(
            get_db(request),
            nome=nome,
            sigla=sigla,
            ordem=ordem,
            ator_id=int(usuario["id"]),
        )
        return redirect_com_flash("/admin/setores", "sucesso", f"Setor '{nome.strip()}' criado.")
    except ValueError as exc:
        return redirect_com_flash("/admin/setores", "erro", str(exc))


@router.post("/admin/setores/{setor_id}/editar")
def admin_editar_setor(
    request: Request,
    setor_id: int,
    csrf_token: str = Form(...),
    nome: str = Form(...),
    sigla: str = Form(default=""),
    ordem: int = Form(default=100),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        atualizar_setor(
            get_db(request),
            setor_id,
            nome=nome,
            sigla=sigla,
            ordem=ordem,
            ator_id=int(usuario["id"]),
        )
        return redirect_com_flash("/admin/setores", "sucesso", "Setor atualizado.")
    except ValueError as exc:
        return redirect_com_flash("/admin/setores", "erro", str(exc))


@router.post("/admin/setores/{setor_id}/ativo")
def admin_setor_ativo(
    request: Request,
    setor_id: int,
    csrf_token: str = Form(...),
    ativo: int = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        alternar_ativo_setor(
            get_db(request), setor_id, ativo == 1, ator_id=int(usuario["id"])
        )
        return redirect_com_flash("/admin/setores", "sucesso", "Status do setor atualizado.")
    except ValueError as exc:
        return redirect_com_flash("/admin/setores", "erro", str(exc))


@router.post("/admin/setores/{setor_id}/excluir")
def admin_excluir_setor(
    request: Request,
    setor_id: int,
    csrf_token: str = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        nome = excluir_setor(get_db(request), setor_id, ator_id=int(usuario["id"]))
        return redirect_com_flash("/admin/setores", "sucesso", f"Setor '{nome}' removido.")
    except ValueError as exc:
        return redirect_com_flash("/admin/setores", "erro", str(exc))


@router.get("/admin/auditoria")
def admin_auditoria_page(request: Request):
    exigir_papeis(request, ("ADMIN",))
    registros = listar_auditoria_recente(get_db(request), limite=150)
    return render(request, "admin_auditoria.html", {"registros": registros})


@router.post("/admin/backup")
def admin_gerar_backup(request: Request, csrf_token: str = Form(...)):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    arquivo = criar_backup_seguro(get_settings(request))
    return FileResponse(
        path=str(arquivo),
        media_type="application/gzip",
        filename=arquivo.name,
    )


@router.post("/admin/modo-edicao")
def admin_alternar_modo_edicao(
    request: Request,
    csrf_token: str = Form(...),
    ativo: int = Form(...),
    next_url: str = Form(default="/painel"),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    settings = get_settings(request)

    destino = next_url.strip() if next_url else "/painel"
    if not destino.startswith("/") or destino.startswith("//"):
        destino = "/painel"

    if ativo == 1:
        resp = redirect_com_flash(destino, "sucesso", "Modo Edição ativado.")
        resp.set_cookie(
            COOKIE_ADMIN_EDIT,
            "1",
            max_age=settings.session_ttl_hours * 3600,
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
        )
        return resp

    if destino.startswith("/admin") or destino.startswith("/triagem"):
        destino = "/painel"
    resp = redirect_com_flash(destino, "sucesso", "Modo Consulta ativado (visão limpa).")
    resp.delete_cookie(COOKIE_ADMIN_EDIT)
    return resp


@router.get("/admin/backups/{nome}")
def admin_baixar_backup(request: Request, nome: str):
    exigir_papeis(request, ("ADMIN",))
    settings = get_settings(request)
    base = settings.backups_dir.resolve()
    alvo = (base / nome).resolve()
    if not alvo.is_relative_to(base) or not alvo.is_file():
        raise HTTPException(status_code=404, detail="Backup não encontrado.")
    return FileResponse(path=str(alvo), media_type="application/gzip", filename=alvo.name)
