from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from sistema_policia.services.despachos import listar_setores
from sistema_policia.services.etiquetas import listar_etiquetas
from sistema_policia.services.processos import (
    STATUS_LABELS,
    atualizar_andamento_analista,
    buscar_processos,
    desvincular_processos_relacionados,
    distribuir_ou_reatribuir_processo,
    excluir_processo,
    listar_carga_analistas,
    obter_arquivo_processo,
    obter_processo_detalhe,
    usuario_pode_acessar_processo,
    vincular_por_nup,
    vincular_processos_relacionados,
)
from sistema_policia.web.deps import (
    _formatar_data_br,
    exigir_papeis,
    exigir_usuario,
    get_broker,
    get_db,
    get_settings,
    redirect_com_flash,
    render,
    validar_csrf,
)

router = APIRouter()


@router.get("/minha-fila")
def minha_fila_page(
    request: Request,
    filtro: str = Query(default="abertos"),
    q: str = Query(default=""),
):
    usuario = exigir_usuario(request)
    conn = get_db(request)

    kwargs: dict = {
        "q": q,
        "responsavel_id": int(usuario["id"]),
        "limite": 150,
    }

    if filtro == "urgentes":
        kwargs["apenas_abertos"] = True
        kwargs["apenas_urgentes"] = True
    elif filtro == "hc":
        kwargs["apenas_abertos"] = True
        kwargs["apenas_hc"] = True
    elif filtro == "aguardando_retorno":
        kwargs["status"] = "AGUARDANDO_RETORNO"
    elif filtro == "concluidos":
        kwargs["status"] = "CONCLUIDO"
    elif filtro == "todos":
        pass
    else:
        filtro = "abertos"
        kwargs["apenas_abertos"] = True

    processos = buscar_processos(conn, usuario, **kwargs)
    return render(
        request,
        "minha_fila.html",
        {
            "processos": processos,
            "filtro": filtro,
            "q": q,
        },
    )


@router.get("/catalogo")
def catalogo_page(
    request: Request,
    q: str = Query(default=""),
    status: str = Query(default=""),
    prioridade: str = Query(default=""),
    hc: str = Query(default=""),
    origem_tipo: str = Query(default=""),
    origem_setor_id: str = Query(default=""),
    responsavel_id: str = Query(default=""),
    etiqueta_id: str = Query(default=""),
    periodo: str = Query(default=""),
    data_inicio: str = Query(default=""),
    data_fim: str = Query(default=""),
    prazo_filtro: str = Query(default=""),
    ordem: str = Query(default=""),
    atrasados: str = Query(default=""),
    retornos: str = Query(default=""),
    incluir_concluidos: str = Query(default=""),
):
    usuario = exigir_usuario(request)
    conn = get_db(request)
    resp_int = int(responsavel_id) if responsavel_id.isdigit() else None
    etiq_int = int(etiqueta_id) if etiqueta_id.isdigit() else None
    origem_setor_int = int(origem_setor_id) if origem_setor_id.isdigit() else None
    mostrar_concluidos = incluir_concluidos == "1" or status == "CONCLUIDO"

    processos = buscar_processos(
        conn,
        usuario,
        q=q,
        status=status,
        prioridade=prioridade,
        responsavel_id=resp_int,
        etiqueta_id=etiq_int,
        periodo=periodo,
        data_inicio=data_inicio,
        data_fim=data_fim,
        prazo_filtro=prazo_filtro,
        ordem=ordem,
        excluir_concluidos=(not mostrar_concluidos),
        apenas_atrasados=(atrasados == "1"),
        apenas_retornos=(retornos == "1"),
        apenas_hc=(hc == "1"),
        origem_tipo=origem_tipo,
        origem_setor_id=origem_setor_int,
        limite=200,
    )
    carga = listar_carga_analistas(conn)
    etiquetas_ativas = listar_etiquetas(conn, apenas_ativas=True)
    setores_filtro = listar_setores(conn, apenas_ativos=False)
    return render(
        request,
        "catalogo.html",
        {
            "processos": processos,
            "carga": carga,
            "etiquetas_ativas": etiquetas_ativas,
            "setores_filtro": setores_filtro,
            "q": q,
            "status_filtro": status,
            "prioridade_filtro": prioridade,
            "hc_filtro": hc == "1",
            "origem_tipo_filtro": origem_tipo.strip().upper(),
            "origem_setor_filtro": origem_setor_int,
            "responsavel_filtro": resp_int,
            "etiqueta_filtro": etiq_int,
            "periodo_filtro": periodo,
            "data_inicio": data_inicio,
            "data_fim": data_fim,
            "prazo_filtro": prazo_filtro,
            "ordem_filtro": ordem,
            "atrasados": atrasados == "1",
            "retornos": retornos == "1",
            "incluir_concluidos": mostrar_concluidos,
        },
    )


@router.get("/api/busca-rapida")
def api_busca_rapida(
    request: Request,
    q: str = Query(default=""),
    incluir_concluidos: str = Query(default=""),
    limite: int = Query(default=8, ge=1, le=20),
):
    usuario = exigir_usuario(request)
    q_limpa = q.strip()
    if len(q_limpa) < 2:
        return JSONResponse({"resultados": []})

    itens = buscar_processos(
        get_db(request),
        usuario,
        q=q_limpa,
        ordem="relevancia",
        excluir_concluidos=(incluir_concluidos != "1"),
        limite=limite,
    )
    resultados = [
        {
            "id": int(it["id"]),
            "nup": it["nup"],
            "titulo": it["resumo_gabinete"] or it["assunto"],
            "assunto_suite": it["assunto"] if it["resumo_gabinete"] else "",
            "status": it["status"],
            "status_label": STATUS_LABELS.get(it["status"], it["status"]),
            "prioridade": it["prioridade"],
            "eh_hc": bool(it.get("eh_hc")),
            "origem_tipo": it.get("origem_tipo") or "",
            "responsavel_nome": it["responsavel_nome"] or "Aguardando triagem",
            "prazo_br": _formatar_data_br(it["prazo"]),
            "esta_atrasado": bool(it["esta_atrasado"]),
            "snippet_html": it.get("snippet_html", ""),
            "match_campo": it.get("match_campo", ""),
            "etiquetas": [{"nome": e["nome"], "cor": e["cor"]} for e in it.get("etiquetas", [])],
        }
        for it in itens
    ]
    return JSONResponse({"resultados": resultados})


@router.get("/processos/{processo_id}")
def processo_detalhe_page(
    request: Request,
    processo_id: int,
    arquivo_id: int | None = Query(default=None),
):
    usuario = exigir_usuario(request)
    conn = get_db(request)
    if not usuario_pode_acessar_processo(conn, usuario, processo_id):
        raise HTTPException(status_code=403, detail="Você não tem permissão para acessar este processo.")

    proc = obter_processo_detalhe(conn, processo_id)
    if proc is None:
        raise HTTPException(status_code=404, detail="Processo não encontrado.")

    arquivo_ativo_id = arquivo_id
    if arquivo_ativo_id is None and proc["arquivos"]:
        arquivo_ativo_id = int(proc["arquivos"][0]["id"])

    carga = listar_carga_analistas(conn)
    etiquetas_ativas = listar_etiquetas(conn, apenas_ativas=True)
    setores_ativos = listar_setores(conn, apenas_ativos=True)
    etiqueta_ids_proc = {int(e["id"]) for e in proc.get("etiquetas", [])}
    return render(
        request,
        "processo_detalhe.html",
        {
            "proc": proc,
            "arquivo_ativo_id": arquivo_ativo_id,
            "carga": carga,
            "etiquetas_ativas": etiquetas_ativas,
            "setores_ativos": setores_ativos,
            "etiqueta_ids_proc": etiqueta_ids_proc,
        },
    )


@router.post("/processos/{processo_id}/andamento")
def processo_atualizar_andamento(
    request: Request,
    processo_id: int,
    csrf_token: str = Form(...),
    novo_status: str = Form(default=""),
    observacao: str = Form(default=""),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    try:
        atualizar_andamento_analista(
            get_db(request),
            processo_id=processo_id,
            ator=usuario,
            novo_status=novo_status or None,
            observacao=observacao,
            settings=get_settings(request),
        )
        return redirect_com_flash(f"/processos/{processo_id}", "sucesso", "Andamento registrado.")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        return redirect_com_flash(f"/processos/{processo_id}", "erro", str(exc))


@router.post("/processos/{processo_id}/atribuir")
def processo_reatribuir(
    request: Request,
    processo_id: int,
    csrf_token: str = Form(...),
    responsavel_id: int = Form(...),
    resumo_gabinete: str | None = Form(default=None),
    atualizar_etiquetas: str = Form(default=""),
    etiqueta_ids: list[int] = Form(default=[]),
    etiqueta_outros_texto: str | None = Form(default=None),
    prioridade: str = Form(default="NORMAL"),
    eh_hc: str = Form(default="0"),
    atualizar_hc: str = Form(default=""),
    origem_tipo: str | None = Form(default=None),
    origem_setor_id: str = Form(default=""),
    prazo: str = Form(default=""),
    categoria_interna: str = Form(default=""),
    observacao: str = Form(default=""),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    try:
        proc = distribuir_ou_reatribuir_processo(
            get_db(request),
            get_settings(request),
            processo_id=processo_id,
            responsavel_id=responsavel_id,
            ator_id=int(usuario["id"]),
            resumo_gabinete=resumo_gabinete,
            etiqueta_ids=etiqueta_ids if atualizar_etiquetas == "1" else None,
            etiqueta_outros_texto=etiqueta_outros_texto,
            prioridade=prioridade,
            eh_hc=(eh_hc == "1") if atualizar_hc == "1" else None,
            origem_tipo=origem_tipo if origem_tipo else None,
            origem_setor_id=int(origem_setor_id) if origem_setor_id.isdigit() else None,
            prazo=prazo,
            categoria_interna=categoria_interna,
            observacao=observacao,
            broker=get_broker(request),
        )
        return redirect_com_flash(
            f"/processos/{processo_id}",
            "sucesso",
            f"Processo atribuído para {proc.get('responsavel_nome', '')}.",
        )
    except ValueError as exc:
        return redirect_com_flash(f"/processos/{processo_id}", "erro", str(exc))


@router.get("/processos/{processo_id}/pdf")
def processo_pdf_stream(
    request: Request,
    processo_id: int,
    arquivo_id: int | None = Query(default=None),
    download: int = Query(default=0),
):
    usuario = exigir_usuario(request)
    conn = get_db(request)
    if not usuario_pode_acessar_processo(conn, usuario, processo_id):
        raise HTTPException(status_code=403, detail="Você não tem permissão para acessar este documento.")

    encontrado = obter_arquivo_processo(conn, get_settings(request), processo_id, arquivo_id=arquivo_id)
    if encontrado is None:
        raise HTTPException(status_code=404, detail="Arquivo PDF não encontrado.")

    meta, caminho = encontrado
    nome_seguro = Path(str(meta["nome_original"] or "processo.pdf")).name
    nome_seguro = re.sub(r'[\r\n"\\]+', "_", nome_seguro).strip() or "processo.pdf"
    disposition = "attachment" if download == 1 else "inline"
    return FileResponse(
        path=str(caminho),
        media_type="application/pdf",
        filename=nome_seguro,
        content_disposition_type=disposition,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.post("/processos/{processo_id}/relacionar")
def processo_relacionar(
    request: Request,
    processo_id: int,
    csrf_token: str = Form(...),
    nup_alvo: str = Form(default=""),
    alvo_id: int | None = Form(default=None),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    conn = get_db(request)
    try:
        if alvo_id is not None:
            vincular_processos_relacionados(conn, processo_id, alvo_id, int(usuario["id"]))
        else:
            vincular_por_nup(conn, processo_id, nup_alvo, int(usuario["id"]))
        return redirect_com_flash(f"/processos/{processo_id}", "sucesso", "Processo vinculado como relacionado.")
    except ValueError as exc:
        return redirect_com_flash(f"/processos/{processo_id}", "erro", str(exc))


@router.post("/processos/{processo_id}/relacionar/{alvo_id}/remover")
def processo_desrelacionar(
    request: Request,
    processo_id: int,
    alvo_id: int,
    csrf_token: str = Form(...),
):
    usuario = exigir_usuario(request)
    validar_csrf(usuario, csrf_token)
    desvincular_processos_relacionados(get_db(request), processo_id, alvo_id, int(usuario["id"]))
    return redirect_com_flash(f"/processos/{processo_id}", "sucesso", "Vínculo entre processos removido.")


@router.post("/processos/{processo_id}/excluir")
def processo_excluir(
    request: Request,
    processo_id: int,
    csrf_token: str = Form(...),
):
    usuario = exigir_papeis(request, ("ADMIN",))
    validar_csrf(usuario, csrf_token)
    try:
        nup = excluir_processo(
            get_db(request),
            get_settings(request),
            processo_id,
            int(usuario["id"]),
            apenas_triagem_nova=False,
        )
        return redirect_com_flash("/painel", "sucesso", f"Processo {nup} excluído definitivamente do sistema.")
    except ValueError as exc:
        return redirect_com_flash("/painel", "erro", str(exc))
