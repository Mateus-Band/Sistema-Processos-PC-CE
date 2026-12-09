from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from sistema_policia.services.processos import (
    buscar_processos,
    distribuir_ou_reatribuir_processo,
    listar_carga_analistas,
    obter_processo_detalhe,
    receber_pdfs,
    sugerir_analista_menor_carga,
)
from sistema_policia.web.deps import (
    exigir_papeis,
    get_broker,
    get_db,
    get_settings,
    redirect_com_flash,
    render,
    validar_csrf,
)

router = APIRouter()


@router.get("/triagem")
def triagem_page(
    request: Request,
    processo_id: int | None = Query(default=None),
):
    usuario = exigir_papeis(request, ("ADMIN", "TRIADOR"))
    conn = get_db(request)

    fila_triagem = buscar_processos(conn, usuario, status="AGUARDANDO_DISTRIBUICAO", limite=150)
    carga = listar_carga_analistas(conn)
    sugerido_id = sugerir_analista_menor_carga(carga)

    selecionado = None
    if processo_id is not None:
        selecionado = obter_processo_detalhe(conn, processo_id)
    elif fila_triagem:
        selecionado = obter_processo_detalhe(conn, int(fila_triagem[0]["id"]))

    return render(
        request,
        "triagem.html",
        {
            "fila_triagem": fila_triagem,
            "selecionado": selecionado,
            "carga": carga,
            "sugerido_id": sugerido_id,
        },
    )


@router.post("/triagem/upload")
async def triagem_upload(
    request: Request,
    csrf_token: str = Form(...),
    arquivos: list[UploadFile] = File(...),
    nup_manual: str = Form(default=""),
    categoria_interna: str = Form(default=""),
    prioridade_manual: str = Form(default=""),
    prazo_manual: str = Form(default=""),
    observacao_manual: str = Form(default=""),
    responsavel_id: str = Form(default=""),
):
    usuario = exigir_papeis(request, ("ADMIN", "TRIADOR"))
    validar_csrf(usuario, csrf_token)

    lote: list[tuple[str, bytes]] = []
    for arq in arquivos:
        conteudo = await arq.read()
        if arq.filename or conteudo:
            lote.append((arq.filename or "processo.pdf", conteudo))

    if not lote:
        return redirect_com_flash("/triagem", "erro", "Selecione ao menos um arquivo PDF.")

    dados_manuais = {
        "nup": nup_manual,
        "categoria_interna": categoria_interna,
        "prioridade": prioridade_manual,
        "prazo": prazo_manual,
        "observacao": observacao_manual,
        "responsavel_id": responsavel_id,
    }

    try:
        resultados = receber_pdfs(
            get_db(request),
            get_settings(request),
            lote,
            int(usuario["id"]),
            dados_manuais=dados_manuais,
            broker=get_broker(request),
        )
    except ValueError as exc:
        return redirect_com_flash("/triagem", "erro", str(exc))

    erros = [r for r in resultados if "erro" in r]
    ok = [r for r in resultados if "erro" not in r]
    retornos = sum(1 for r in ok if r.get("foi_retorno"))
    com_ocr = sum(1 for r in ok if r.get("usou_ocr"))

    partes: list[str] = []
    if ok:
        msg_ok = f"{len(ok)} PDF(s) processado(s)"
        if retornos:
            msg_ok += f" ({retornos} retorno(s) de NUP)"
        if com_ocr:
            msg_ok += f" ({com_ocr} via OCR)"
        partes.append(msg_ok + ".")
    if erros:
        partes.append(f"{len(erros)} arquivo(s) com erro: " + "; ".join(f"{e['arquivo']}: {e['erro']}" for e in erros))

    pendentes = [r["processo_id"] for r in ok if r.get("status") == "AGUARDANDO_DISTRIBUICAO"]
    destino = f"/triagem?processo_id={pendentes[0]}" if pendentes else "/triagem"
    tipo = "aviso" if erros and ok else ("erro" if erros and not ok else "sucesso")
    return redirect_com_flash(destino, tipo, " ".join(partes))


@router.post("/triagem/processos/{processo_id}/distribuir")
def triagem_distribuir(
    request: Request,
    processo_id: int,
    csrf_token: str = Form(...),
    responsavel_id: int = Form(...),
    assunto: str = Form(default=""),
    categoria_interna: str = Form(default=""),
    interessado: str = Form(default=""),
    orgao_origem: str = Form(default=""),
    nivel_acesso: str = Form(default="Normal"),
    prioridade: str = Form(default="NORMAL"),
    prazo: str = Form(default=""),
    observacao: str = Form(default=""),
):
    usuario = exigir_papeis(request, ("ADMIN", "TRIADOR"))
    validar_csrf(usuario, csrf_token)
    conn = get_db(request)

    try:
        proc = distribuir_ou_reatribuir_processo(
            conn,
            get_settings(request),
            processo_id=processo_id,
            responsavel_id=responsavel_id,
            ator_id=int(usuario["id"]),
            prioridade=prioridade,
            prazo=prazo,
            assunto=assunto,
            categoria_interna=categoria_interna,
            interessado=interessado,
            orgao_origem=orgao_origem,
            nivel_acesso=nivel_acesso,
            observacao=observacao,
            broker=get_broker(request),
        )
    except ValueError as exc:
        return redirect_com_flash(f"/triagem?processo_id={processo_id}", "erro", str(exc))

    restantes = buscar_processos(conn, usuario, status="AGUARDANDO_DISTRIBUICAO", limite=1)
    destino = f"/triagem?processo_id={restantes[0]['id']}" if restantes else "/triagem"
    return redirect_com_flash(
        destino,
        "sucesso",
        f"Processo {proc.get('nup', '')} distribuído para {proc.get('responsavel_nome', '')}.",
    )


@router.get("/api/triagem/sugerir")
def api_sugerir_analista(request: Request):
    exigir_papeis(request, ("ADMIN", "TRIADOR"))
    carga = listar_carga_analistas(get_db(request))
    sugerido = sugerir_analista_menor_carga(carga)
    return JSONResponse({"sugerido_id": sugerido})
