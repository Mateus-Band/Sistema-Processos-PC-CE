from __future__ import annotations

import base64
import json
import sqlite3
from datetime import date
from pathlib import Path
from typing import Iterable

from fastapi import HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from sistema_policia.config import Settings
from sistema_policia.db import agora_local, connect_db, hoje_iso
from sistema_policia.security import obter_sessao_usuario, verificar_csrf
from sistema_policia.services.notificacoes import NotificationBroker, contar_nao_lidas
from sistema_policia.services.processos import (
    ORIGEM_TIPO_LABELS,
    PRIORIDADE_LABELS,
    STATUS_LABELS,
)
from sistema_policia.services.usuarios import PAPEL_LABELS

COOKIE_SESSION = "pcce_session"
COOKIE_FLASH = "pcce_flash"
COOKIE_ADMIN_EDIT = "pcce_admin_edit"

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _formatar_data_br(valor: str | None) -> str:
    if not valor:
        return "—"
    parte = valor[:10]
    if len(parte) == 10 and parte[4] == "-" and parte[7] == "-":
        yyyy, mm, dd = parte.split("-")
        if len(valor) > 10 and "T" in valor:
            hora = valor[11:16]
            return f"{dd}/{mm}/{yyyy} {hora}"
        return f"{dd}/{mm}/{yyyy}"
    return valor


def _formatar_data_input_br(valor: str | None) -> str:
    if not valor:
        return ""
    parte = valor.strip()[:10]
    if len(parte) == 10 and parte[4] == "-" and parte[7] == "-":
        yyyy, mm, dd = parte.split("-")
        return f"{dd}/{mm}/{yyyy}"
    return parte


def _prazo_humano(prazo: str | None, status: str = "") -> dict:
    if not prazo:
        return {"texto": "Sem prazo", "classe": "normal"}
    try:
        dt = date.fromisoformat(prazo[:10])
    except ValueError:
        return {"texto": _formatar_data_br(prazo), "classe": "normal"}
    if status == "CONCLUIDO":
        return {"texto": _formatar_data_br(prazo), "classe": "ok"}
    hoje = agora_local().date()
    diff = (dt - hoje).days
    if diff < 0:
        return {"texto": f"Atrasado há {abs(diff)}d ({_formatar_data_br(prazo)})", "classe": "urgente"}
    if diff == 0:
        return {"texto": f"Vence hoje ({_formatar_data_br(prazo)})", "classe": "urgente"}
    if diff == 1:
        return {"texto": f"Vence amanhã ({_formatar_data_br(prazo)})", "classe": "alta"}
    if diff <= 3:
        return {"texto": f"Em {diff} dias ({_formatar_data_br(prazo)})", "classe": "alta"}
    return {"texto": f"Em {diff} dias ({_formatar_data_br(prazo)})", "classe": "normal"}


def _carga_nivel(abertos: int, atrasados: int = 0, urgentes: int = 0) -> dict:
    total = int(abertos or 0)
    pct = min(100, total * 8)
    if int(atrasados or 0) > 0 or total >= 12:
        classe = "danger"
    elif int(urgentes or 0) >= 3 or total >= 7:
        classe = "warn"
    else:
        classe = "ok"
    return {"pct": max(pct, 6 if total > 0 else 0), "classe": classe}


templates.env.filters["data_br"] = _formatar_data_br
templates.env.filters["data_input_br"] = _formatar_data_input_br
templates.env.globals["prazo_humano"] = _prazo_humano
templates.env.globals["carga_nivel"] = _carga_nivel


def get_db(request: Request) -> sqlite3.Connection:
    conn = getattr(request.state, "db", None)
    if conn is None:
        conn = connect_db(get_settings(request).db_path)
        request.state.db = conn
    return conn


def fechar_db_request(request: Request) -> None:
    conn = getattr(request.state, "db", None)
    if conn is not None:
        request.state.db = None
        try:
            if conn.in_transaction:
                conn.rollback()
        finally:
            conn.close()


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_broker(request: Request) -> NotificationBroker:
    return request.app.state.broker


def obter_usuario_atual(request: Request) -> dict | None:
    if hasattr(request.state, "usuario_cache"):
        return request.state.usuario_cache
    raw_token = request.cookies.get(COOKIE_SESSION)
    usuario = obter_sessao_usuario(get_db(request), raw_token)
    request.state.usuario_cache = usuario
    return usuario


def exigir_usuario(request: Request, *, permitir_troca_pendente: bool = False) -> dict:
    usuario = obter_usuario_atual(request)
    if usuario is None:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    if int(usuario.get("precisa_trocar_senha") or 0) == 1 and not permitir_troca_pendente:
        if request.url.path.startswith("/api/"):
            raise HTTPException(
                status_code=403,
                detail="É obrigatório alterar sua senha inicial antes de continuar.",
            )
        raise HTTPException(status_code=303, headers={"Location": "/minha-conta"})
    return usuario


def exigir_papeis(request: Request, papeis: Iterable[str]) -> dict:
    usuario = exigir_usuario(request)
    if usuario["papel"] not in set(papeis):
        raise HTTPException(status_code=403, detail="Acesso não autorizado para este perfil.")
    return usuario


def validar_csrf(usuario: dict, csrf_token: str | None) -> None:
    if not verificar_csrf(usuario.get("csrf_token"), csrf_token):
        raise HTTPException(status_code=403, detail="Token de segurança CSRF inválido ou expirado.")


def modo_edicao_ativo(request: Request, usuario: dict | None) -> bool:
    return (
        usuario is not None
        and usuario.get("papel") == "ADMIN"
        and request.cookies.get(COOKIE_ADMIN_EDIT) == "1"
    )


def set_flash(response: Response, tipo: str, texto: str) -> None:
    payload = base64.urlsafe_b64encode(
        json.dumps([{"tipo": tipo, "texto": texto}], ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    response.set_cookie(COOKIE_FLASH, payload, max_age=60, httponly=True, samesite="lax")


def _ler_flashes(request: Request) -> list[dict]:
    raw = request.cookies.get(COOKIE_FLASH)
    if not raw:
        return []
    try:
        dados = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8"))
        if isinstance(dados, list):
            return [d for d in dados if isinstance(d, dict) and "texto" in d]
    except Exception:
        return []
    return []


def redirect_com_flash(url: str, tipo: str, texto: str) -> RedirectResponse:
    resp = RedirectResponse(url=url, status_code=303)
    set_flash(resp, tipo, texto)
    return resp


def render(
    request: Request,
    template_name: str,
    context: dict | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    usuario = obter_usuario_atual(request)
    conn = get_db(request)
    nao_lidas = contar_nao_lidas(conn, int(usuario["id"])) if usuario else 0
    flashes = _ler_flashes(request)

    ctx = {
        "request": request,
        "usuario": usuario,
        "modo_edicao": modo_edicao_ativo(request, usuario),
        "csrf_token": usuario["csrf_token"] if usuario else "",
        "nao_lidas": nao_lidas,
        "flashes": flashes,
        "status_labels": STATUS_LABELS,
        "prioridade_labels": PRIORIDADE_LABELS,
        "origem_tipo_labels": ORIGEM_TIPO_LABELS,
        "papel_labels": PAPEL_LABELS,
        "hoje": hoje_iso(),
    }
    if context:
        ctx.update(context)

    response = templates.TemplateResponse(
        request,
        template_name,
        ctx,
        status_code=status_code,
        headers=headers,
    )
    if flashes:
        response.delete_cookie(COOKIE_FLASH)
    return response
