from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from sistema_policia.parser_suite import extrair_dados_pdf_suite
from sistema_policia.services.etiquetas import listar_etiquetas, obter_etiquetas_processo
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
    etiquetas = listar_etiquetas(conn, apenas_ativas=True)
    sugerido_id = sugerir_analista_menor_carga(carga)

    selecionado = None
    if processo_id is not None:
        selecionado = obter_processo_detalhe(conn, processo_id)
    elif fila_triagem:
        selecionado = obter_processo_detalhe(conn, int(fila_triagem[0]["id"]))

    etiqueta_ids_selecionado = (
        {int(e["id"]) for e in selecionado.get("etiquetas", [])} if selecionado else set()
    )

    return render(
        request,
        "triagem.html",
        {
            "fila_triagem": fila_triagem,
            "selecionado": selecionado,
            "carga": carga,
            "etiquetas": etiquetas,
            "etiqueta_ids_selecionado": etiqueta_ids_selecionado,
            "sugerido_id": sugerido_id,
        },
    )


@router.post("/triagem/upload")
async def triagem_upload(
    request: Request,
    csrf_token: str = Form(...),
    arquivos: list[UploadFile] = File(...),
    modo: str = Form(default="lote"),
    nup_manual: str = Form(default=""),
    resumo_gabinete: str = Form(default=""),
    etiqueta_ids: list[int] = Form(default=[]),
    etiqueta_outros_texto: str = Form(default=""),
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

    modo_norm = (modo or "lote").strip().lower()
    if modo_norm == "unitario":
        if len(lote) != 1:
            return redirect_com_flash("/triagem", "erro", "A entrada unitária aceita apenas 1 PDF por vez.")
        if len(resumo_gabinete.strip()) < 3:
            return redirect_com_flash(
                "/triagem",
                "erro",
                "Na entrada unitária, é obrigatório preencher o Resumo / Descrição do Gabinete.",
            )

    dados_manuais = {
        "nup": nup_manual,
        "resumo_gabinete": resumo_gabinete if modo_norm == "unitario" else "",
        "etiqueta_ids": etiqueta_ids if modo_norm == "unitario" else [],
        "etiqueta_outros_texto": etiqueta_outros_texto if modo_norm == "unitario" else "",
        "categoria_interna": categoria_interna,
        "prioridade": prioridade_manual,
        "prazo": prazo_manual,
        "observacao": observacao_manual,
        "responsavel_id": responsavel_id if modo_norm == "unitario" else "",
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
    resumo_gabinete: str = Form(default=""),
    etiqueta_ids: list[int] = Form(default=[]),
    etiqueta_outros_texto: str = Form(default=""),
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
            resumo_gabinete=resumo_gabinete,
            etiqueta_ids=etiqueta_ids,
            etiqueta_outros_texto=etiqueta_outros_texto,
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


@router.post("/api/triagem/preview")
async def api_preview_pdf(
    request: Request,
    arquivo: UploadFile = File(...),
):
    usuario = exigir_papeis(request, ("ADMIN", "TRIADOR"))
    csrf_header = request.headers.get("x-csrf-token")
    validar_csrf(usuario, csrf_header)

    settings = get_settings(request)
    pdf_bytes = await arquivo.read()
    if not pdf_bytes:
        return JSONResponse({"erro": "Arquivo vazio."}, status_code=400)
    if len(pdf_bytes) > settings.max_upload_bytes:
        return JSONResponse({"erro": f"Arquivo excede {settings.max_upload_mb} MB."}, status_code=400)

    try:
        extraido = extrair_dados_pdf_suite(pdf_bytes, filename=arquivo.filename or "")
    except ValueError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=400)

    conn = get_db(request)
    retorno_info: dict = {
        "foi_retorno": False,
        "qtd_entradas": 1,
        "ultimo_responsavel_id": None,
        "ultimo_responsavel_nome": "",
        "resumo_existente": "",
        "etiqueta_ids_existentes": [],
        "etiqueta_outros_existente": "",
        "prazo_existente": "",
    }
    if extraido.nup:
        row = conn.execute(
            """
            SELECT p.*, COALESCE(r.nome_completo, ur.nome_completo, '') AS ultimo_nome,
                   COALESCE(p.responsavel_id, p.ultimo_responsavel_id) AS ultimo_id
            FROM processos p
            LEFT JOIN usuarios r ON r.id = p.responsavel_id
            LEFT JOIN usuarios ur ON ur.id = p.ultimo_responsavel_id
            WHERE p.nup = ?
            """,
            (extraido.nup,),
        ).fetchone()
        if row is not None:
            etiq = obter_etiquetas_processo(conn, int(row["id"]))
            retorno_info = {
                "foi_retorno": True,
                "qtd_entradas": int(row["qtd_entradas"]) + 1,
                "ultimo_responsavel_id": row["ultimo_id"],
                "ultimo_responsavel_nome": row["ultimo_nome"],
                "resumo_existente": row["resumo_gabinete"] or "",
                "etiqueta_ids_existentes": [int(e["id"]) for e in etiq],
                "etiqueta_outros_existente": row["etiqueta_outros_texto"] or "",
                "prazo_existente": row["prazo"] or "",
            }

    return JSONResponse(
        {
            "nup": extraido.nup or "",
            "assunto": extraido.assunto,
            "interessado": extraido.interessado,
            "orgao_origem": extraido.orgao_origem,
            "unidade_atual": extraido.unidade_atual,
            "nivel_acesso": extraido.nivel_acesso,
            "prioridade_sugerida": extraido.prioridade_sugerida,
            "prazo_sugerido": extraido.prazo_sugerido,
            "trecho_sugerido": extraido.trecho_sugerido,
            "num_paginas": extraido.num_paginas,
            "usou_ocr": extraido.usou_ocr,
            **retorno_info,
        }
    )


@router.get("/api/triagem/sugerir")
def api_sugerir_analista(request: Request):
    exigir_papeis(request, ("ADMIN", "TRIADOR"))
    carga = listar_carga_analistas(get_db(request))
    sugerido = sugerir_analista_menor_carga(carga)
    return JSONResponse({"sugerido_id": sugerido})
