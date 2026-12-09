from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import StreamingResponse

from sistema_policia.services.notificacoes import (
    listar_notificacoes,
    marcar_lida,
    marcar_todas_lidas,
)
from sistema_policia.web.deps import (
    exigir_usuario,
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
    notifs = listar_notificacoes(get_db(request), int(usuario["id"]), limite=100)
    return render(request, "notificacoes.html", {"notifs": notifs})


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


@router.get("/api/notificacoes/stream")
async def notificacoes_sse_stream(
    request: Request,
    once: int = Query(default=0),
):
    usuario = exigir_usuario(request)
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
                    yield f"event: notificacao\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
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
