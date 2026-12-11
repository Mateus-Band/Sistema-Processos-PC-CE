from __future__ import annotations

from fastapi import APIRouter, Form, Query, Request

from sistema_policia.services.processos import (
    buscar_processos,
    listar_carga_analistas,
    obter_resumo_painel,
)
from sistema_policia.services.usuarios import atualizar_disponibilidade
from sistema_policia.web.deps import (
    exigir_papeis,
    exigir_usuario,
    get_db,
    redirect_com_flash,
    render,
    validar_csrf,
)

router = APIRouter()


@router.get("/painel")
def painel_chefe(
    request: Request,
    q: str = Query(default=""),
    responsavel_id: str = Query(default=""),
):
    usuario = exigir_usuario(request)
    conn = get_db(request)

    resumo = obter_resumo_painel(conn)
    carga = listar_carga_analistas(conn)
    resp_filter = int(responsavel_id) if responsavel_id.isdigit() else None

    if q.strip() or resp_filter is not None:
        processos_destaque = buscar_processos(
            conn,
            usuario,
            q=q,
            responsavel_id=resp_filter,
            excluir_concluidos=True,
            limite=80,
        )
    else:
        processos_destaque = buscar_processos(
            conn,
            usuario,
            apenas_abertos=True,
            limite=40,
        )

    aguardando = buscar_processos(conn, usuario, status="AGUARDANDO_DISTRIBUICAO", limite=25)

    return render(
        request,
        "painel_chefe.html",
        {
            "resumo": resumo,
            "carga": carga,
            "processos_destaque": processos_destaque,
            "aguardando": aguardando,
            "q": q,
            "responsavel_id_filtro": resp_filter,
        },
    )


@router.post("/painel/analistas/{usuario_id}/disponibilidade")
def painel_mudar_disponibilidade(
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
        return redirect_com_flash("/painel", "sucesso", "Disponibilidade do analista atualizada.")
    except ValueError as exc:
        return redirect_com_flash("/painel", "erro", str(exc))
