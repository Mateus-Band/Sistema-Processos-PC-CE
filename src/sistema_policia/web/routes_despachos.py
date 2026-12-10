from __future__ import annotations

from fastapi import APIRouter, Form, Query, Request

from sistema_policia.services.despachos import (
    STATUS_DESPACHO_LABELS,
    listar_despachos,
    listar_setores,
    obter_resumo_despachos,
    registrar_despacho_externo,
    registrar_retorno_despacho,
)
from sistema_policia.web.deps import (
    exigir_usuario,
    get_db,
    redirect_com_flash,
    render,
    validar_csrf,
)

router = APIRouter()


@router.get("/despachos")
def despachos_page(
    request: Request,
    status: str = Query(default="EM_TRANSITO"),
    setor_id: str = Query(default=""),
    prazo_filtro: str = Query(default=""),
    q: str = Query(default=""),
):
    exigir_usuario(request)
    conn = get_db(request)
    st_norm = (status or "EM_TRANSITO").strip().upper()
    if st_norm not in ("EM_TRANSITO", "RETORNADO", "TODOS"):
        st_norm = "EM_TRANSITO"
    setor_int = int(setor_id) if setor_id.isdigit() else None

    resumo_despachos = obter_resumo_despachos(conn)
    despachos = listar_despachos(
        conn,
        status=st_norm,
        setor_id=setor_int,
        prazo_filtro=prazo_filtro,
        q=q,
        limite=200,
    )
    setores = listar_setores(conn, apenas_ativos=False)
    return render(
        request,
        "despachos.html",
        {
            "resumo_despachos": resumo_despachos,
            "despachos": despachos,
            "setores": setores,
            "status_filtro": st_norm,
            "setor_filtro": setor_int,
            "prazo_filtro": prazo_filtro,
            "q": q,
            "status_despacho_labels": STATUS_DESPACHO_LABELS,
        },
    )


@router.post("/processos/{processo_id}/despachar")
def processo_despachar_externo(
    request: Request,
    processo_id: int,
    csrf_token: str = Form(...),
    setor_id: str = Form(default=""),
    anotacao: str = Form(default=""),
    prazo_retorno: str = Form(default=""),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    if not setor_id.isdigit():
        return redirect_com_flash(f"/processos/{processo_id}", "erro", "Selecione um setor de destino válido.")
    try:
        registrar_despacho_externo(
            get_db(request),
            processo_id=processo_id,
            setor_id=int(setor_id),
            anotacao=anotacao,
            prazo_retorno=prazo_retorno,
            ator_id=int(usuario["id"]),
        )
        return redirect_com_flash(
            f"/processos/{processo_id}",
            "sucesso",
            "Processo despachado para outro setor. Status atualizado para Aguardando Retorno.",
        )
    except ValueError as exc:
        return redirect_com_flash(f"/processos/{processo_id}", "erro", str(exc))


@router.post("/despachos/{despacho_id}/retorno")
def despacho_registrar_retorno(
    request: Request,
    despacho_id: int,
    csrf_token: str = Form(...),
    observacao_retorno: str = Form(default=""),
    next_url: str = Form(default="/despachos"),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    destino = next_url.strip() if next_url else "/despachos"
    if not destino.startswith("/") or destino.startswith("//"):
        destino = "/despachos"
    try:
        desp = registrar_retorno_despacho(
            get_db(request),
            despacho_id=despacho_id,
            ator_id=int(usuario["id"]),
            observacao_retorno=observacao_retorno,
            reabrir_em_analise=True,
        )
        return redirect_com_flash(
            destino,
            "sucesso",
            f"Retorno do processo {desp.get('nup', '')} registrado (status Em Análise).",
        )
    except ValueError as exc:
        return redirect_com_flash(destino, "erro", str(exc))
