from __future__ import annotations

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from sistema_policia.parser_suite import extrair_dados_pdf_suite
from sistema_policia.services.despachos import listar_setores
from sistema_policia.services.etiquetas import listar_etiquetas, obter_etiquetas_processo
from sistema_policia.services.processos import (
    STATUS_LABELS,
    buscar_processos,
    buscar_processos_semelhantes,
    cancelar_atualizacao_pendente,
    confirmar_atualizacao_pendente,
    contar_distribuidos_hoje,
    distribuir_ou_reatribuir_processo,
    excluir_processo,
    listar_atualizacoes_pendentes,
    listar_carga_analistas,
    obter_processo_detalhe,
    receber_pdfs,
    sugerir_analista_menor_carga,
    sugerir_etiquetas_para_pdf,
    sugerir_origem_setor,
)
from sistema_policia.web.deps import (
    _formatar_data_br,
    exigir_usuario,
    get_broker,
    get_db,
    get_settings,
    redirect_com_flash,
    render,
    validar_csrf,
)

router = APIRouter()

_UPLOAD_CHUNK_BYTES = 1024 * 1024


class _UploadValidationError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


async def _ler_upload_pdf_seguro(
    arquivo: UploadFile,
    *,
    max_bytes: int,
    max_mb: int,
    restante_lote: int | None = None,
    max_batch_mb: int = 200,
) -> bytes:
    """Lê o upload em chunks validando cabeçalho %PDF- e limites antes de consumir RAM."""
    chunks: list[bytes] = []
    total = 0
    cabecalho_ok = False
    amostra_inicio = b""
    limite_lote = restante_lote if restante_lote is not None else max_bytes

    try:
        while True:
            pedaco = await arquivo.read(_UPLOAD_CHUNK_BYTES)
            if not pedaco:
                break
            total += len(pedaco)
            if total > max_bytes:
                raise _UploadValidationError(
                    f"Arquivo excede o limite de {max_mb} MB.",
                    status_code=413,
                )
            if total > limite_lote:
                raise _UploadValidationError(
                    f"O lote excede o limite total de {max_batch_mb} MB.",
                    status_code=413,
                )
            if not cabecalho_ok:
                amostra_inicio = (amostra_inicio + pedaco).lstrip()
                if len(amostra_inicio) >= 5:
                    if not amostra_inicio.startswith(b"%PDF-"):
                        raise _UploadValidationError(
                            "Arquivo inválido: cabeçalho %PDF- não encontrado.",
                            status_code=400,
                        )
                    cabecalho_ok = True
            chunks.append(pedaco)
    finally:
        await arquivo.close()

    if total == 0:
        raise _UploadValidationError("Arquivo vazio.", status_code=400)
    if not cabecalho_ok and not amostra_inicio.startswith(b"%PDF-"):
        raise _UploadValidationError(
            "Arquivo inválido: cabeçalho %PDF- não encontrado.",
            status_code=400,
        )
    return b"".join(chunks)


@router.get("/triagem")
def triagem_page(
    request: Request,
    processo_id: int | None = Query(default=None),
):
    usuario = exigir_usuario(request)
    conn = get_db(request)

    fila_triagem = buscar_processos(conn, usuario, status="AGUARDANDO_DISTRIBUICAO", limite=150)
    atualizacoes_pendentes = listar_atualizacoes_pendentes(conn)
    carga = listar_carga_analistas(conn)
    etiquetas = listar_etiquetas(conn, apenas_ativas=True)
    setores = listar_setores(conn, apenas_ativos=True)
    sugerido_id = sugerir_analista_menor_carga(carga)
    distribuidos_hoje = contar_distribuidos_hoje(conn)

    selecionado = None
    if processo_id is not None:
        selecionado = obter_processo_detalhe(conn, processo_id)
    elif fila_triagem:
        selecionado = obter_processo_detalhe(conn, int(fila_triagem[0]["id"]))

    etiqueta_ids_selecionado = (
        {int(e["id"]) for e in selecionado.get("etiquetas", [])} if selecionado else set()
    )
    semelhantes_selecionado = (
        buscar_processos_semelhantes(
            conn,
            texto_busca=selecionado.get("resumo_gabinete") or "",
            assunto=selecionado.get("assunto") or "",
            interessado=selecionado.get("interessado") or "",
            trecho=selecionado.get("trecho_sugerido") or "",
            excluir_processo_id=int(selecionado["id"]),
            excluir_nup=selecionado.get("nup") or "",
            limite=5,
        )
        if selecionado
        else []
    )

    return render(
        request,
        "triagem.html",
        {
            "fila_triagem": fila_triagem,
            "atualizacoes_pendentes": atualizacoes_pendentes,
            "selecionado": selecionado,
            "semelhantes_selecionado": semelhantes_selecionado,
            "carga": carga,
            "etiquetas": etiquetas,
            "setores": setores,
            "etiqueta_ids_selecionado": etiqueta_ids_selecionado,
            "sugerido_id": sugerido_id,
            "distribuidos_hoje": distribuidos_hoje,
        },
    )


@router.post("/triagem/upload")
async def triagem_upload(
    request: Request,
    csrf_token: str = Form(...),
    arquivos: list[UploadFile] = File(...),
    modo: str = Form(default="lote"),
    confirmar_atualizacao: str = Form(default="0"),
    nup_manual: str = Form(default=""),
    resumo_gabinete: str = Form(default=""),
    etiqueta_ids: list[int] = Form(default=[]),
    etiqueta_outros_texto: str = Form(default=""),
    categoria_interna: str = Form(default=""),
    prioridade_manual: str = Form(default=""),
    eh_hc: str = Form(default=""),
    origem_tipo: str = Form(default=""),
    origem_setor_id: str = Form(default=""),
    prazo_manual: str = Form(default=""),
    observacao_manual: str = Form(default=""),
    responsavel_id: str = Form(default=""),
    relacionado_ids: list[int] = Form(default=[]),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    settings = get_settings(request)

    if len(arquivos) > settings.max_batch_files:
        for arq in arquivos:
            await arq.close()
        return redirect_com_flash(
            "/triagem",
            "erro",
            f"O lote excede o limite máximo de {settings.max_batch_files} arquivos por envio.",
        )

    lote: list[tuple[str, bytes]] = []
    erros_leitura: list[dict] = []
    bytes_lote = 0
    for arq in arquivos:
        restante = settings.max_batch_upload_bytes - bytes_lote
        try:
            conteudo = await _ler_upload_pdf_seguro(
                arq,
                max_bytes=settings.max_upload_bytes,
                max_mb=settings.max_upload_mb,
                restante_lote=restante,
                max_batch_mb=settings.max_batch_upload_mb,
            )
            bytes_lote += len(conteudo)
            lote.append((arq.filename or "processo.pdf", conteudo))
        except _UploadValidationError as exc:
            if exc.status_code == 413 and "lote" in exc.message.lower():
                return redirect_com_flash("/triagem", "erro", exc.message)
            if not arq.filename and exc.message == "Arquivo vazio.":
                continue
            erros_leitura.append({"arquivo": arq.filename or "processo.pdf", "erro": exc.message})

    if not lote and not erros_leitura:
        return redirect_com_flash("/triagem", "erro", "Selecione ao menos um arquivo PDF.")
    if not lote:
        msg_erros = "; ".join(f"{e['arquivo']}: {e['erro']}" for e in erros_leitura)
        return redirect_com_flash("/triagem", "erro", f"{len(erros_leitura)} arquivo(s) com erro: {msg_erros}")

    modo_norm = (modo or "lote").strip().lower()
    confirmado = confirmar_atualizacao == "1"
    if modo_norm == "unitario":
        if len(lote) + len(erros_leitura) != 1:
            return redirect_com_flash("/triagem", "erro", "A entrada unitária aceita apenas 1 PDF por vez.")
        if not confirmado and len(resumo_gabinete.strip()) < 3:
            return redirect_com_flash(
                "/triagem",
                "erro",
                "Na entrada unitária, é obrigatório preencher o Resumo / Descrição do Gabinete.",
            )

    dados_manuais = {
        "nup": nup_manual,
        "resumo_gabinete": resumo_gabinete if modo_norm == "unitario" else "",
        "etiqueta_ids": etiqueta_ids if modo_norm == "unitario" else None,
        "etiqueta_outros_texto": etiqueta_outros_texto if modo_norm == "unitario" else "",
        "categoria_interna": categoria_interna,
        "prioridade": prioridade_manual,
        "eh_hc": eh_hc if modo_norm == "unitario" else "",
        "atualizar_hc": "1" if modo_norm == "unitario" else "",
        "origem_tipo": origem_tipo if modo_norm == "unitario" else "",
        "origem_setor_id": origem_setor_id if modo_norm == "unitario" else "",
        "prazo": prazo_manual,
        "observacao": observacao_manual,
        "responsavel_id": responsavel_id if modo_norm == "unitario" else "",
        "relacionado_ids": relacionado_ids if modo_norm == "unitario" else [],
    }

    try:
        resultados = receber_pdfs(
            get_db(request),
            settings,
            lote,
            int(usuario["id"]),
            dados_manuais=dados_manuais,
            broker=get_broker(request),
            confirmar_atualizacao=confirmado,
        )
    except ValueError as exc:
        return redirect_com_flash("/triagem", "erro", str(exc))

    erros = [*erros_leitura, *[r for r in resultados if "erro" in r]]
    pendentes_conf = [r for r in resultados if r.get("pendente_confirmacao")]
    ok = [r for r in resultados if "erro" not in r and not r.get("pendente_confirmacao")]
    retornos = sum(1 for r in ok if r.get("foi_retorno"))
    mantidos = sum(1 for r in ok if r.get("mantido_com_analista"))
    com_ocr = sum(1 for r in ok if r.get("usou_ocr"))

    partes: list[str] = []
    if ok:
        msg_ok = f"{len(ok)} PDF(s) processado(s)"
        if retornos:
            msg_ok += f" ({retornos} retorno(s) de NUP)"
        if mantidos:
            msg_ok += f" ({mantidos} atualizado(s) mantendo com o analista)"
        if com_ocr:
            msg_ok += f" ({com_ocr} via OCR)"
        partes.append(msg_ok + ".")
    if pendentes_conf:
        partes.append(
            f"{len(pendentes_conf)} processo(s) já catalogado(s) aguardando confirmação (Sim | Cancelar) abaixo."
        )
    if erros:
        partes.append(f"{len(erros)} arquivo(s) com erro: " + "; ".join(f"{e['arquivo']}: {e['erro']}" for e in erros))

    pendentes_fila = [r["processo_id"] for r in ok if r.get("status") == "AGUARDANDO_DISTRIBUICAO"]
    destino = f"/triagem?processo_id={pendentes_fila[0]}" if pendentes_fila else "/triagem"
    tipo = "aviso" if (pendentes_conf or (erros and ok)) else ("erro" if erros and not ok else "sucesso")
    return redirect_com_flash(destino, tipo, " ".join(partes))


@router.post("/triagem/pendentes/{pendente_id}/confirmar")
def triagem_confirmar_pendente(
    request: Request,
    pendente_id: int,
    csrf_token: str = Form(...),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    try:
        res = confirmar_atualizacao_pendente(
            get_db(request),
            get_settings(request),
            pendente_id,
            int(usuario["id"]),
            broker=get_broker(request),
        )
    except ValueError as exc:
        return redirect_com_flash("/triagem", "erro", str(exc))

    if res.get("status") == "AGUARDANDO_DISTRIBUICAO":
        return redirect_com_flash(
            f"/triagem?processo_id={res['processo_id']}",
            "sucesso",
            f"Processo {res['nup']} atualizado (v{res['versao']}) e movido para triagem como retorno.",
        )
    return redirect_com_flash(
        "/triagem",
        "sucesso",
        f"Processo {res['nup']} atualizado com PDF v{res['versao']} mantendo com o analista atual.",
    )


@router.post("/triagem/pendentes/{pendente_id}/cancelar")
def triagem_cancelar_pendente(
    request: Request,
    pendente_id: int,
    csrf_token: str = Form(...),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    cancelar_atualizacao_pendente(get_db(request), get_settings(request), pendente_id)
    return redirect_com_flash(
        "/triagem",
        "sucesso",
        "Atualização cancelada. O processo existente não foi alterado.",
    )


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
    eh_hc: str = Form(default="0"),
    atualizar_hc: str = Form(default=""),
    origem_tipo: str = Form(default=""),
    origem_setor_id: str = Form(default=""),
    prazo: str = Form(default=""),
    observacao: str = Form(default=""),
    relacionado_ids: list[int] = Form(default=[]),
):
    usuario = exigir_usuario(request)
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
            eh_hc=(eh_hc == "1") if atualizar_hc == "1" else None,
            origem_tipo=origem_tipo if origem_tipo else None,
            origem_setor_id=int(origem_setor_id) if origem_setor_id.isdigit() else None,
            prazo=prazo,
            assunto=assunto,
            categoria_interna=categoria_interna,
            interessado=interessado,
            orgao_origem=orgao_origem,
            nivel_acesso=nivel_acesso,
            observacao=observacao,
            relacionado_ids=relacionado_ids,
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


@router.post("/triagem/processos/{processo_id}/descartar")
def triagem_descartar_processo(
    request: Request,
    processo_id: int,
    csrf_token: str = Form(...),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    try:
        nup = excluir_processo(
            get_db(request),
            get_settings(request),
            processo_id,
            int(usuario["id"]),
            apenas_triagem_nova=True,
        )
        return redirect_com_flash("/triagem", "sucesso", f"PDF {nup} cancelado e removido da fila.")
    except ValueError as exc:
        return redirect_com_flash(f"/triagem?processo_id={processo_id}", "erro", str(exc))


@router.post("/api/triagem/preview")
async def api_preview_pdf(
    request: Request,
    arquivo: UploadFile = File(...),
):
    usuario = exigir_usuario(request)
    csrf_header = request.headers.get("x-csrf-token")
    validar_csrf(usuario, csrf_header)

    settings = get_settings(request)
    try:
        pdf_bytes = await _ler_upload_pdf_seguro(
            arquivo,
            max_bytes=settings.max_upload_bytes,
            max_mb=settings.max_upload_mb,
        )
    except _UploadValidationError as exc:
        return JSONResponse({"erro": exc.message}, status_code=exc.status_code)

    try:
        extraido = extrair_dados_pdf_suite(pdf_bytes, filename=arquivo.filename or "")
    except ValueError as exc:
        return JSONResponse({"erro": str(exc)}, status_code=400)

    conn = get_db(request)
    retorno_info: dict = {
        "ja_catalogado": False,
        "processo_id_existente": None,
        "status_atual": "",
        "status_atual_label": "",
        "responsavel_atual_nome": "",
        "versao_atual": 0,
        "foi_retorno": False,
        "qtd_entradas": 1,
        "ultimo_responsavel_id": None,
        "ultimo_responsavel_nome": "",
        "resumo_existente": "",
        "etiqueta_ids_existentes": [],
        "etiqueta_outros_existente": "",
        "prazo_existente": "",
        "eh_hc_existente": False,
        "origem_tipo_existente": "",
        "origem_setor_id_existente": None,
    }
    if extraido.nup:
        row = conn.execute(
            """
            SELECT p.*, COALESCE(r.nome_completo, '') AS resp_atual_nome,
                   COALESCE(r.nome_completo, ur.nome_completo, '') AS ultimo_nome,
                   COALESCE(p.responsavel_id, p.ultimo_responsavel_id) AS ultimo_id,
                   COALESCE((SELECT MAX(pa.versao) FROM processo_arquivos pa WHERE pa.processo_id = p.id), 1) AS versao_atual
            FROM processos p
            LEFT JOIN usuarios r ON r.id = p.responsavel_id
            LEFT JOIN usuarios ur ON ur.id = p.ultimo_responsavel_id
            WHERE p.nup = ?
            """,
            (extraido.nup,),
        ).fetchone()
        if row is not None:
            etiq = obter_etiquetas_processo(conn, int(row["id"]))
            st = str(row["status"])
            retorno_info = {
                "ja_catalogado": True,
                "processo_id_existente": int(row["id"]),
                "status_atual": st,
                "status_atual_label": STATUS_LABELS.get(st, st),
                "responsavel_atual_nome": row["resp_atual_nome"],
                "versao_atual": int(row["versao_atual"]),
                "foi_retorno": True,
                "qtd_entradas": int(row["qtd_entradas"]) + 1,
                "ultimo_responsavel_id": row["ultimo_id"],
                "ultimo_responsavel_nome": row["ultimo_nome"],
                "resumo_existente": row["resumo_gabinete"] or "",
                "etiqueta_ids_existentes": [int(e["id"]) for e in etiq],
                "etiqueta_outros_existente": row["etiqueta_outros_texto"] or "",
                "prazo_existente": row["prazo"] or "",
                "eh_hc_existente": bool(row["eh_hc"]),
                "origem_tipo_existente": row["origem_tipo"] or "",
                "origem_setor_id_existente": row["origem_setor_id"],
            }

    semelhantes = buscar_processos_semelhantes(
        conn,
        texto_busca="",
        assunto=extraido.assunto,
        interessado=extraido.interessado,
        trecho=extraido.trecho_sugerido,
        excluir_nup=extraido.nup or "",
        limite=5,
    )
    for it in semelhantes:
        it["prazo_br"] = _formatar_data_br(it.get("prazo"))

    origem_setor_sugerido = sugerir_origem_setor(
        conn,
        orgao_origem=extraido.orgao_origem,
        interessado=extraido.interessado,
        texto_extraido=extraido.texto_extraido,
    )
    etiquetas_sugeridas = sugerir_etiquetas_para_pdf(
        conn,
        assunto=extraido.assunto,
        interessado=extraido.interessado,
        trecho=extraido.trecho_sugerido,
        texto_extraido=extraido.texto_extraido,
        eh_hc=extraido.eh_hc,
        origem_tipo=extraido.origem_tipo_sugerido,
    )

    return JSONResponse(
        {
            "nup": extraido.nup or "",
            "assunto": extraido.assunto,
            "interessado": extraido.interessado,
            "orgao_origem": extraido.orgao_origem,
            "unidade_atual": extraido.unidade_atual,
            "nivel_acesso": extraido.nivel_acesso,
            "prioridade_sugerida": extraido.prioridade_sugerida,
            "eh_hc": extraido.eh_hc,
            "origem_tipo_sugerido": extraido.origem_tipo_sugerido,
            "origem_setor_id_sugerido": origem_setor_sugerido,
            "etiqueta_ids_sugeridas": etiquetas_sugeridas,
            "prazo_sugerido": extraido.prazo_sugerido,
            "trecho_sugerido": extraido.trecho_sugerido,
            "num_paginas": extraido.num_paginas,
            "usou_ocr": extraido.usou_ocr,
            "semelhantes": semelhantes,
            **retorno_info,
        }
    )


@router.get("/api/triagem/semelhantes")
def api_triagem_semelhantes(
    request: Request,
    q: str = Query(default=""),
    assunto: str = Query(default=""),
    interessado: str = Query(default=""),
    excluir_id: int | None = Query(default=None),
    excluir_nup: str = Query(default=""),
):
    exigir_usuario(request)
    itens = buscar_processos_semelhantes(
        get_db(request),
        texto_busca=q,
        assunto=assunto,
        interessado=interessado,
        excluir_processo_id=excluir_id,
        excluir_nup=excluir_nup,
        limite=5,
    )
    for it in itens:
        it["prazo_br"] = _formatar_data_br(it.get("prazo"))
    return JSONResponse({"semelhantes": itens})


@router.get("/api/triagem/sugerir")
def api_sugerir_analista(request: Request):
    exigir_usuario(request)
    carga = listar_carga_analistas(get_db(request))
    sugerido = sugerir_analista_menor_carga(carga)
    return JSONResponse({"sugerido_id": sugerido})
