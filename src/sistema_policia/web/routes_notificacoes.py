from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from sistema_policia.services.alertas import (
    avaliar_alertas_ativos_usuario,
    registrar_soneca_alerta,
)
from sistema_policia.services.notificacoes import (
    limpar_notificacoes_lidas_antigas,
    limpar_notificacoes_lidas_usuario,
    listar_notificacoes,
    marcar_lida,
    marcar_todas_lidas,
)
from sistema_policia.web.deps import (
    exigir_usuario,
    fechar_db_request,
    get_broker,
    get_db,
    redirect_com_flash,
    render,
    validar_csrf,
)

router = APIRouter()


@router.get("/notificacoes")
def notificacoes_page(request: Request):
    usuario = exigir_usuario(request)
    conn = get_db(request)
    limpar_notificacoes_lidas_antigas(conn)
    notifs = listar_notificacoes(conn, int(usuario["id"]), limite=100)
    alertas_ativos = avaliar_alertas_ativos_usuario(conn, usuario)
    return render(
        request,
        "notificacoes.html",
        {"notifs": notifs, "alertas_ativos": alertas_ativos},
    )


@router.get("/api/alertas/ativos")
def api_alertas_ativos(request: Request):
    usuario = exigir_usuario(request)
    alertas = avaliar_alertas_ativos_usuario(get_db(request), usuario)
    return JSONResponse({"alertas": alertas})


@router.post("/api/alertas/soneca")
async def api_alertas_soneca(request: Request):
    usuario = exigir_usuario(request)
    content_type = (request.headers.get("content-type") or "").lower()
    csrf_header = request.headers.get("x-csrf-token")
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"erro": "JSON inválido."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"erro": "Corpo inválido."}, status_code=400)
        csrf_token = csrf_header or str(body.get("csrf_token") or "")
        validar_csrf(usuario, csrf_token)
        proc_raw = body.get("processo_id")
        origem = str(body.get("origem") or "PROCESSO")
        desp_raw = body.get("despacho_id")
        opcao_soneca = str(body.get("opcao_soneca") or "")
        comentario = str(body.get("comentario") or "")
    else:
        form = await request.form()
        csrf_token = csrf_header or str(form.get("csrf_token") or "")
        validar_csrf(usuario, csrf_token)
        proc_raw = form.get("processo_id")
        origem = str(form.get("origem") or "PROCESSO")
        desp_raw = form.get("despacho_id")
        opcao_soneca = str(form.get("opcao_soneca") or "")
        comentario = str(form.get("comentario") or "")

    if not str(proc_raw or "").isdigit():
        return JSONResponse({"erro": "Processo inválido."}, status_code=400)
    desp_id = (
        int(desp_raw)
        if desp_raw not in (None, "", 0, "0") and str(desp_raw).isdigit()
        else None
    )

    try:
        res = registrar_soneca_alerta(
            get_db(request),
            usuario=usuario,
            processo_id=int(proc_raw),
            origem=origem,
            opcao_soneca=opcao_soneca,
            comentario=comentario,
            despacho_id=desp_id,
        )
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=400)


@router.post("/notificacoes/{notif_id}/lida")
def notificacao_marcar_lida(
    request: Request,
    notif_id: int,
    csrf_token: str = Form(...),
    next_url: str = Form(default="/notificacoes"),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    marcar_lida(get_db(request), int(usuario["id"]), notif_id)
    destino = next_url if next_url.startswith("/") else "/notificacoes"
    return redirect_com_flash(destino, "sucesso", "Notificação marcada como lida.")


@router.post("/notificacoes/ler-todas")
def notificacoes_ler_todas(request: Request, csrf_token: str = Form(...)):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    marcar_todas_lidas(get_db(request), int(usuario["id"]))
    return redirect_com_flash("/notificacoes", "sucesso", "Todas as notificações foram marcadas como lidas.")


@router.post("/notificacoes/limpar-lidas")
def notificacoes_limpar_lidas(request: Request, csrf_token: str = Form(...)):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    qtd = limpar_notificacoes_lidas_usuario(get_db(request), int(usuario["id"]))
    msg = (
        f"{qtd} notificação(ões) lida(s) removida(s)."
        if qtd > 0
        else "Nenhuma notificação lida para limpar."
    )
    return redirect_com_flash("/notificacoes", "sucesso", msg)


@router.get("/api/notificacoes/stream")
async def notificacoes_sse_stream(
    request: Request,
    once: int = Query(default=0),
):
    usuario = exigir_usuario(request)
    fechar_db_request(request)
    usuario_id = int(usuario["id"])
    broker = get_broker(request)
    loop = asyncio.get_running_loop()
    queue = broker.inscrever(usuario_id, loop)

    async def event_generator():
        try:
            yield "event: ping\ndata: {}\n\n"
            if once == 1:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=20.0)
                    evento = str(payload.get("evento") or "notificacao")
                    yield f"event: {evento}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            broker.desinscrever(usuario_id, loop, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
