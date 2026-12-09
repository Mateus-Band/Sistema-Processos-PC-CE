from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from sistema_policia.config import Settings
from sistema_policia.db import (
    agora_iso,
    agora_local,
    hoje_iso,
    sanitize_fts_query,
    sync_processo_fts,
)
from sistema_policia.parser_suite import extrair_dados_pdf_suite, normalizar_nup
from sistema_policia.services.etiquetas import (
    definir_etiquetas_processo,
    mapa_etiquetas_por_processos,
    obter_etiquetas_processo,
)
from sistema_policia.services.notificacoes import NotificationBroker, criar_notificacao

PRIORIDADES = ("NORMAL", "ALTA", "URGENTE")
STATUS_LISTA = (
    "AGUARDANDO_DISTRIBUICAO",
    "NA_FILA",
    "EM_ANALISE",
    "AGUARDANDO_RETORNO",
    "CONCLUIDO",
)
STATUS_ANALISTA = ("NA_FILA", "EM_ANALISE", "AGUARDANDO_RETORNO", "CONCLUIDO")

STATUS_LABELS = {
    "AGUARDANDO_DISTRIBUICAO": "Aguardando Distribuição",
    "NA_FILA": "Na Fila",
    "EM_ANALISE": "Em Análise",
    "AGUARDANDO_RETORNO": "Aguardando Retorno",
    "CONCLUIDO": "Concluído",
}

PRIORIDADE_LABELS = {
    "NORMAL": "Normal",
    "ALTA": "Alta",
    "URGENTE": "Urgente (Fura-fila)",
}


def _sanitizar_nome_arquivo(filename: str) -> str:
    base = Path(filename or "processo.pdf").name
    limpo = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not limpo:
        limpo = "processo"
    if not limpo.lower().endswith(".pdf"):
        limpo += ".pdf"
    return limpo[:120]


def _validar_prazo(prazo: str | None) -> str | None:
    if prazo is None:
        return None
    val = prazo.strip()
    if not val:
        return None
    date.fromisoformat(val)
    return val


def registrar_auditoria(
    conn: sqlite3.Connection,
    processo_id: int | None,
    usuario_id: int | None,
    acao: str,
    resumo: str,
    detalhes: dict | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            processo_id,
            usuario_id,
            acao,
            resumo,
            json.dumps(detalhes or {}, ensure_ascii=False),
            agora_iso(),
        ),
    )


def _salvar_pdf_disco(
    settings: Settings, processo_id: int, versao: int, nome_original: str, pdf_bytes: bytes
) -> str:
    pasta = settings.pdfs_dir / f"proc_{processo_id}"
    pasta.mkdir(parents=True, exist_ok=True)
    nome_seguro = _sanitizar_nome_arquivo(nome_original)
    destino = pasta / f"v{versao:03d}_{nome_seguro}"
    destino.write_bytes(pdf_bytes)
    return str(destino.relative_to(settings.pdfs_dir))


def _validar_analista_destino(conn: sqlite3.Connection, responsavel_id: int) -> dict:
    row = conn.execute(
        """
        SELECT id, username, nome_completo, email, papel, disponibilidade, ativo
        FROM usuarios WHERE id = ?
        """,
        (responsavel_id,),
    ).fetchone()
    if row is None or not row["ativo"]:
        raise ValueError("Analista responsável não encontrado ou inativo.")
    if row["papel"] != "ANALISTA":
        raise ValueError("Somente usuários com papel ANALISTA podem receber processos.")
    return dict(row)


def receber_pdfs(
    conn: sqlite3.Connection,
    settings: Settings,
    arquivos: list[tuple[str, bytes]],
    usuario_id: int,
    *,
    dados_manuais: dict | None = None,
    broker: NotificationBroker | None = None,
) -> list[dict]:
    """Processa 1 ou mais PDFs vindos do Suite, cataloga novos NUPs e detecta retornos."""
    if not arquivos:
        raise ValueError("Nenhum arquivo PDF enviado.")
    if dados_manuais and len(arquivos) > 1:
        # Em lote, apenas campos comuns opcionais (prazo/prioridade/observação) são aplicados, nunca NUP único.
        dados_comuns = {k: v for k, v in dados_manuais.items() if k not in {"nup", "assunto", "interessado"}}
    else:
        dados_comuns = dados_manuais or {}

    resultados: list[dict] = []
    settings.ensure_dirs()

    for nome_arquivo, pdf_bytes in arquivos:
        if not pdf_bytes:
            resultados.append({"arquivo": nome_arquivo, "erro": "Arquivo vazio."})
            continue
        if len(pdf_bytes) > settings.max_upload_bytes:
            resultados.append(
                {
                    "arquivo": nome_arquivo,
                    "erro": f"Arquivo excede o limite de {settings.max_upload_mb} MB.",
                }
            )
            continue

        try:
            extraido = extrair_dados_pdf_suite(pdf_bytes, filename=nome_arquivo)
        except ValueError as exc:
            resultados.append({"arquivo": nome_arquivo, "erro": str(exc)})
            continue

        nup_manual = (dados_comuns.get("nup") or "").strip()
        if nup_manual:
            norm = normalizar_nup(nup_manual)
            nup, nup_digitos = norm if norm else (nup_manual, re.sub(r"\D", "", nup_manual))
        elif extraido.nup:
            nup, nup_digitos = extraido.nup, extraido.nup_digitos
        else:
            token = secrets.token_hex(2).upper()
            nup = f"SEM-NUP-{agora_local().strftime('%Y%m%d')}-{token}"
            nup_digitos = ""

        assunto = (dados_comuns.get("assunto") or extraido.assunto or "Assunto não identificado").strip()
        resumo_gabinete = (dados_comuns.get("resumo_gabinete") or "").strip()
        categoria_interna = (dados_comuns.get("categoria_interna") or "").strip()
        interessado = (dados_comuns.get("interessado") or extraido.interessado or "").strip()
        orgao_origem = (dados_comuns.get("orgao_origem") or extraido.orgao_origem or "").strip()
        unidade_atual = (extraido.unidade_atual or "").strip()
        nivel_acesso = (dados_comuns.get("nivel_acesso") or extraido.nivel_acesso or "Normal").strip()

        prioridade_raw = (dados_comuns.get("prioridade") or extraido.prioridade_sugerida or "NORMAL").strip().upper()
        prioridade = prioridade_raw if prioridade_raw in PRIORIDADES else "NORMAL"

        prazo_informado = _validar_prazo(dados_comuns.get("prazo"))
        prazo = prazo_informado if prazo_informado else (extraido.prazo_sugerido or None)
        observacao = (dados_comuns.get("observacao") or "").strip()

        etiqueta_ids_raw = dados_comuns.get("etiqueta_ids")
        etiqueta_ids: list[int] | None = (
            [int(eid) for eid in etiqueta_ids_raw if str(eid).isdigit()]
            if isinstance(etiqueta_ids_raw, (list, tuple))
            else None
        )
        etiqueta_outros_texto = (dados_comuns.get("etiqueta_outros_texto") or "").strip()

        resp_id_raw = dados_comuns.get("responsavel_id")
        responsavel_id: int | None = int(resp_id_raw) if resp_id_raw not in (None, "", 0, "0") else None
        analista_destino = _validar_analista_destino(conn, responsavel_id) if responsavel_id else None

        sha256_hex = hashlib.sha256(pdf_bytes).hexdigest()
        agora = agora_iso()

        existente = conn.execute(
            "SELECT * FROM processos WHERE nup = ?",
            (nup,),
        ).fetchone()

        if existente is not None:
            resumo_efetivo = resumo_gabinete or (existente["resumo_gabinete"] or "").strip()
            if responsavel_id and len(resumo_efetivo) < 3:
                raise ValueError(
                    "É obrigatório preencher o Resumo / Descrição do Gabinete antes de distribuir o processo."
                )

            processo_id = int(existente["id"])
            versao = int(
                conn.execute(
                    "SELECT COALESCE(MAX(versao), 0) + 1 FROM processo_arquivos WHERE processo_id = ?",
                    (processo_id,),
                ).fetchone()[0]
            )
            caminho_rel = _salvar_pdf_disco(settings, processo_id, versao, nome_arquivo, pdf_bytes)
            conn.execute(
                """
                INSERT INTO processo_arquivos (
                    processo_id, versao, nome_original, caminho_relativo, sha256,
                    tamanho_bytes, num_paginas, usou_ocr, enviado_por_id, criado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    processo_id,
                    versao,
                    Path(nome_arquivo or "processo.pdf").name,
                    caminho_rel,
                    sha256_hex,
                    len(pdf_bytes),
                    extraido.num_paginas,
                    1 if extraido.usou_ocr else 0,
                    usuario_id,
                    agora,
                ),
            )

            ultimo_resp = existente["responsavel_id"] or existente["ultimo_responsavel_id"]
            novo_resp = responsavel_id if responsavel_id else None
            novo_status = "NA_FILA" if novo_resp else "AGUARDANDO_DISTRIBUICAO"
            novo_ultimo = novo_resp if novo_resp else ultimo_resp
            novo_texto = (
                extraido.texto_extraido
                if len(extraido.texto_extraido) >= len(existente["texto_extraido"]) * 0.5
                else f"{existente['texto_extraido']}\n\n--- Retorno v{versao} ---\n{extraido.texto_extraido}".strip()
            )
            nova_qtd = int(existente["qtd_entradas"]) + 1
            novo_trecho = extraido.trecho_sugerido or existente["trecho_sugerido"]

            conn.execute(
                """
                UPDATE processos SET
                    resumo_gabinete = ?,
                    trecho_sugerido = ?,
                    unidade_atual = COALESCE(NULLIF(?, ''), unidade_atual),
                    prioridade = CASE WHEN ? != 'NORMAL' THEN ? ELSE prioridade END,
                    prazo = COALESCE(?, prazo),
                    observacao_atual = CASE WHEN ? != '' THEN ? ELSE observacao_atual END,
                    status = ?,
                    responsavel_id = ?,
                    ultimo_responsavel_id = ?,
                    qtd_entradas = ?,
                    foi_retorno = 1,
                    texto_extraido = ?,
                    usou_ocr = MAX(usou_ocr, ?),
                    atualizado_em = ?,
                    distribuido_em = CASE WHEN ? IS NOT NULL THEN ? ELSE distribuido_em END,
                    concluido_em = NULL
                WHERE id = ?
                """,
                (
                    resumo_efetivo,
                    novo_trecho,
                    unidade_atual,
                    prioridade,
                    prioridade,
                    prazo,
                    observacao,
                    observacao,
                    novo_status,
                    novo_resp,
                    novo_ultimo,
                    nova_qtd,
                    novo_texto,
                    1 if extraido.usou_ocr else 0,
                    agora,
                    novo_resp,
                    agora,
                    processo_id,
                ),
            )
            if etiqueta_ids is not None:
                definir_etiquetas_processo(conn, processo_id, etiqueta_ids, etiqueta_outros_texto)

            resumo_ret = f"Retorno do NUP {nup} ({nova_qtd}ª entrada, PDF v{versao})."
            if observacao:
                resumo_ret += f" Obs.: {observacao}"
            registrar_auditoria(
                conn,
                processo_id,
                usuario_id,
                "RETORNO_NUP",
                resumo_ret,
                {
                    "versao": versao,
                    "qtd_entradas": nova_qtd,
                    "responsavel_id": novo_resp,
                    "ultimo_responsavel_id": novo_ultimo,
                },
            )
            sync_processo_fts(conn, processo_id)

            if novo_resp and analista_destino:
                desc_notif = resumo_efetivo or assunto
                criar_notificacao(
                    conn,
                    settings,
                    usuario_id=novo_resp,
                    processo_id=processo_id,
                    tipo="PROCESSO_RETORNO",
                    titulo=f"Retorno de processo: {nup}",
                    mensagem=f"O processo {nup} ({desc_notif}) retornou ao gabinete e foi direcionado à sua fila.",
                    broker=broker,
                    enviar_email=True,
                    prioridade=prioridade,
                )

            conn.commit()
            resultados.append(
                {
                    "arquivo": nome_arquivo,
                    "processo_id": processo_id,
                    "nup": nup,
                    "foi_retorno": True,
                    "qtd_entradas": nova_qtd,
                    "status": novo_status,
                    "prioridade": prioridade,
                    "usou_ocr": extraido.usou_ocr,
                }
            )
            continue

        # Novo processo
        if responsavel_id and len(resumo_gabinete) < 3:
            raise ValueError(
                "É obrigatório preencher o Resumo / Descrição do Gabinete antes de distribuir o processo."
            )

        status_inicial = "NA_FILA" if responsavel_id else "AGUARDANDO_DISTRIBUICAO"
        cur = conn.execute(
            """
            INSERT INTO processos (
                nup, nup_digitos, assunto, resumo_gabinete, etiqueta_outros_texto,
                trecho_sugerido, categoria_interna, interessado, orgao_origem,
                unidade_atual, nivel_acesso, prioridade, status, prazo,
                responsavel_id, ultimo_responsavel_id, criado_por_id,
                qtd_entradas, foi_retorno, data_abertura_suite, texto_extraido,
                usou_ocr, observacao_atual, criado_em, atualizado_em, distribuido_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                nup,
                nup_digitos,
                assunto,
                resumo_gabinete,
                "",
                extraido.trecho_sugerido,
                categoria_interna,
                interessado,
                orgao_origem,
                unidade_atual,
                nivel_acesso,
                prioridade,
                status_inicial,
                prazo,
                responsavel_id,
                responsavel_id,
                usuario_id,
                extraido.data_abertura_suite,
                extraido.texto_extraido,
                1 if extraido.usou_ocr else 0,
                observacao,
                agora,
                agora,
                agora if responsavel_id else None,
            ),
        )
        processo_id = int(cur.lastrowid)
        if etiqueta_ids:
            definir_etiquetas_processo(conn, processo_id, etiqueta_ids, etiqueta_outros_texto)

        caminho_rel = _salvar_pdf_disco(settings, processo_id, 1, nome_arquivo, pdf_bytes)
        conn.execute(
            """
            INSERT INTO processo_arquivos (
                processo_id, versao, nome_original, caminho_relativo, sha256,
                tamanho_bytes, num_paginas, usou_ocr, enviado_por_id, criado_em
            ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                processo_id,
                Path(nome_arquivo or "processo.pdf").name,
                caminho_rel,
                sha256_hex,
                len(pdf_bytes),
                extraido.num_paginas,
                1 if extraido.usou_ocr else 0,
                usuario_id,
                agora,
            ),
        )

        resumo_up = f"Processo {nup} catalogado ({extraido.num_paginas} pág.)."
        if observacao:
            resumo_up += f" Obs.: {observacao}"
        registrar_auditoria(
            conn,
            processo_id,
            usuario_id,
            "UPLOAD_PROCESSO",
            resumo_up,
            {"origem_layout": extraido.origem_layout, "usou_ocr": extraido.usou_ocr},
        )
        if responsavel_id and analista_destino:
            desc_notif = resumo_gabinete or assunto
            registrar_auditoria(
                conn,
                processo_id,
                usuario_id,
                "DISTRIBUICAO",
                f"Distribuído na entrada para {analista_destino['nome_completo']}",
                {"responsavel_id": responsavel_id, "prioridade": prioridade, "prazo": prazo},
            )
            criar_notificacao(
                conn,
                settings,
                usuario_id=responsavel_id,
                processo_id=processo_id,
                tipo="NOVA_DISTRIBUICAO",
                titulo=f"Novo processo atribuído: {nup}",
                mensagem=f"{desc_notif} — Prioridade: {PRIORIDADE_LABELS.get(prioridade, prioridade)}",
                broker=broker,
                enviar_email=True,
                prioridade=prioridade,
            )

        sync_processo_fts(conn, processo_id)
        conn.commit()
        resultados.append(
            {
                "arquivo": nome_arquivo,
                "processo_id": processo_id,
                "nup": nup,
                "foi_retorno": False,
                "qtd_entradas": 1,
                "status": status_inicial,
                "prioridade": prioridade,
                "usou_ocr": extraido.usou_ocr,
            }
        )

    return resultados


def listar_carga_analistas(conn: sqlite3.Connection) -> list[dict]:
    """Retorna todos os analistas ativos com sua carga atual de processos."""
    hoje = hoje_iso()
    rows = conn.execute(
        """
        SELECT
            u.id,
            u.username,
            u.nome_completo,
            u.disponibilidade,
            SUM(CASE WHEN p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') THEN 1 ELSE 0 END) AS total_abertos,
            SUM(CASE WHEN p.status = 'NA_FILA' THEN 1 ELSE 0 END) AS total_na_fila,
            SUM(CASE WHEN p.status = 'EM_ANALISE' THEN 1 ELSE 0 END) AS total_em_analise,
            SUM(CASE WHEN p.status = 'AGUARDANDO_RETORNO' THEN 1 ELSE 0 END) AS total_aguardando_retorno,
            SUM(CASE WHEN p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') AND p.prioridade = 'URGENTE' THEN 1 ELSE 0 END) AS total_urgentes,
            SUM(CASE WHEN p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ? THEN 1 ELSE 0 END) AS total_atrasados,
            SUM(CASE WHEN p.status = 'CONCLUIDO' AND substr(COALESCE(p.concluido_em, ''), 1, 10) = ? THEN 1 ELSE 0 END) AS concluidos_hoje,
            MAX(p.distribuido_em) AS ultima_distribuicao_em
        FROM usuarios u
        LEFT JOIN processos p ON p.responsavel_id = u.id
        WHERE u.papel = 'ANALISTA' AND u.ativo = 1
        GROUP BY u.id
        ORDER BY u.nome_completo ASC
        """,
        (hoje, hoje),
    ).fetchall()
    return [dict(r) for r in rows]


def sugerir_analista_menor_carga(carga_analistas: list[dict]) -> int | None:
    """Sugere o analista ATIVO com menor carga ponderada (para auxílio à triadora)."""
    disponiveis = [a for a in carga_analistas if a["disponibilidade"] == "ATIVO"]
    if not disponiveis:
        return None
    disponiveis.sort(
        key=lambda a: (
            int(a["total_abertos"]) + int(a["total_urgentes"]),
            int(a["total_atrasados"]),
            a["ultima_distribuicao_em"] or "",
            int(a["id"]),
        )
    )
    return int(disponiveis[0]["id"])


def distribuir_ou_reatribuir_processo(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    processo_id: int,
    responsavel_id: int,
    ator_id: int,
    resumo_gabinete: str | None = None,
    etiqueta_ids: list[int] | None = None,
    etiqueta_outros_texto: str | None = None,
    prioridade: str | None = None,
    prazo: str | None = None,
    assunto: str | None = None,
    categoria_interna: str | None = None,
    interessado: str | None = None,
    orgao_origem: str | None = None,
    nivel_acesso: str | None = None,
    observacao: str | None = None,
    broker: NotificationBroker | None = None,
) -> dict:
    proc = conn.execute("SELECT * FROM processos WHERE id = ?", (processo_id,)).fetchone()
    if proc is None:
        raise ValueError("Processo não encontrado.")

    resumo_final = (
        resumo_gabinete.strip()
        if resumo_gabinete is not None
        else (proc["resumo_gabinete"] or "").strip()
    )
    if len(resumo_final) < 3:
        raise ValueError(
            "É obrigatório preencher o Resumo / Descrição do Gabinete antes de distribuir o processo."
        )

    analista = _validar_analista_destino(conn, responsavel_id)
    agora = agora_iso()

    nova_prioridade = proc["prioridade"]
    if prioridade:
        p_up = prioridade.strip().upper()
        if p_up not in PRIORIDADES:
            raise ValueError(f"Prioridade inválida: {prioridade}")
        nova_prioridade = p_up

    novo_prazo = proc["prazo"]
    if prazo is not None:
        novo_prazo = _validar_prazo(prazo)

    novo_assunto = assunto.strip() if assunto is not None and assunto.strip() else proc["assunto"]
    nova_cat = categoria_interna.strip() if categoria_interna is not None else proc["categoria_interna"]
    novo_inter = interessado.strip() if interessado is not None else proc["interessado"]
    novo_orgao = orgao_origem.strip() if orgao_origem is not None else proc["orgao_origem"]
    novo_nivel = nivel_acesso.strip() if nivel_acesso is not None and nivel_acesso.strip() else proc["nivel_acesso"]
    obs_limpa = observacao.strip() if observacao is not None else ""
    nova_obs = obs_limpa if obs_limpa else proc["observacao_atual"]

    anterior_id = proc["responsavel_id"]
    novo_status = "NA_FILA" if proc["status"] in ("AGUARDANDO_DISTRIBUICAO", "CONCLUIDO") else proc["status"]
    foi_reatribuicao = anterior_id is not None and int(anterior_id) != int(responsavel_id)

    conn.execute(
        """
        UPDATE processos SET
            assunto = ?,
            resumo_gabinete = ?,
            categoria_interna = ?,
            interessado = ?,
            orgao_origem = ?,
            nivel_acesso = ?,
            prioridade = ?,
            prazo = ?,
            observacao_atual = ?,
            responsavel_id = ?,
            ultimo_responsavel_id = ?,
            status = ?,
            atualizado_em = ?,
            distribuido_em = COALESCE(distribuido_em, ?),
            concluido_em = CASE WHEN ? = 'CONCLUIDO' THEN concluido_em ELSE NULL END
        WHERE id = ?
        """,
        (
            novo_assunto,
            resumo_final,
            nova_cat,
            novo_inter,
            novo_orgao,
            novo_nivel,
            nova_prioridade,
            novo_prazo,
            nova_obs,
            responsavel_id,
            responsavel_id,
            novo_status,
            agora,
            agora,
            novo_status,
            processo_id,
        ),
    )

    if etiqueta_ids is not None:
        definir_etiquetas_processo(
            conn,
            processo_id,
            etiqueta_ids,
            etiqueta_outros_texto if etiqueta_outros_texto is not None else proc["etiqueta_outros_texto"],
        )

    acao = "REATRIBUICAO" if foi_reatribuicao else "DISTRIBUICAO"
    resumo = (
        f"Reatribuído para {analista['nome_completo']}"
        if foi_reatribuicao
        else f"Distribuído para {analista['nome_completo']}"
    )
    if nova_prioridade == "URGENTE":
        resumo += " [URGENTE]"
    if novo_prazo:
        resumo += f" (Prazo: {novo_prazo})"
    if obs_limpa:
        resumo += f" — Obs.: {obs_limpa}"

    registrar_auditoria(
        conn,
        processo_id,
        ator_id,
        acao,
        resumo,
        {
            "responsavel_id": responsavel_id,
            "responsavel_anterior_id": anterior_id,
            "prioridade": nova_prioridade,
            "prazo": novo_prazo,
        },
    )
    sync_processo_fts(conn, processo_id)

    if anterior_id is None or int(anterior_id) != int(responsavel_id):
        tipo = "PROCESSO_RETORNO" if proc["foi_retorno"] else ("REATRIBUICAO" if foi_reatribuicao else "NOVA_DISTRIBUICAO")
        desc_notif = resumo_final or novo_assunto
        criar_notificacao(
            conn,
            settings,
            usuario_id=responsavel_id,
            processo_id=processo_id,
            tipo=tipo,
            titulo=f"{'Processo reatribuído' if foi_reatribuicao else 'Processo na sua fila'}: {proc['nup']}",
            mensagem=f"{desc_notif} — Prioridade: {PRIORIDADE_LABELS.get(nova_prioridade, nova_prioridade)}",
            broker=broker,
            enviar_email=True,
            prioridade=nova_prioridade,
        )
        if foi_reatribuicao and anterior_id is not None:
            criar_notificacao(
                conn,
                settings,
                usuario_id=int(anterior_id),
                processo_id=processo_id,
                tipo="REATRIBUICAO_SAIDA",
                titulo=f"Processo movido: {proc['nup']}",
                mensagem=f"O processo {proc['nup']} foi reatribuído para {analista['nome_completo']}.",
                broker=broker,
                enviar_email=False,
                prioridade="NORMAL",
            )

    conn.commit()
    return obter_processo_detalhe(conn, processo_id) or {}


def usuario_pode_acessar_processo(conn: sqlite3.Connection, usuario: dict, processo_id: int) -> bool:
    papel = usuario.get("papel")
    if papel in ("ADMIN", "TRIADOR"):
        return True
    uid = int(usuario["id"])
    row = conn.execute(
        """
        SELECT 1 FROM processos p
        WHERE p.id = ? AND (
            p.responsavel_id = ?
            OR p.ultimo_responsavel_id = ?
            OR EXISTS (
                SELECT 1 FROM auditoria a
                WHERE a.processo_id = p.id
                  AND (
                      a.usuario_id = ?
                      OR json_extract(a.detalhes_json, '$.responsavel_id') = ?
                      OR json_extract(a.detalhes_json, '$.responsavel_anterior_id') = ?
                  )
            )
        )
        """,
        (processo_id, uid, uid, uid, uid, uid),
    ).fetchone()
    return row is not None


def atualizar_andamento_analista(
    conn: sqlite3.Connection,
    *,
    processo_id: int,
    ator: dict,
    novo_status: str | None = None,
    observacao: str | None = None,
) -> None:
    if not usuario_pode_acessar_processo(conn, ator, processo_id):
        raise PermissionError("Sem permissão para alterar este processo.")

    proc = conn.execute("SELECT * FROM processos WHERE id = ?", (processo_id,)).fetchone()
    if proc is None:
        raise ValueError("Processo não encontrado.")

    agora = agora_iso()
    status_final = proc["status"]
    if novo_status:
        st = novo_status.strip().upper()
        if st not in STATUS_ANALISTA:
            raise ValueError(f"Status inválido para andamento: {novo_status}")
        status_final = st

    obs_limpa = observacao.strip() if observacao else ""
    obs_final = obs_limpa if obs_limpa else proc["observacao_atual"]
    concluido_em = agora if status_final == "CONCLUIDO" else None

    conn.execute(
        """
        UPDATE processos SET
            status = ?,
            observacao_atual = ?,
            atualizado_em = ?,
            concluido_em = ?
        WHERE id = ?
        """,
        (status_final, obs_final, agora, concluido_em, processo_id),
    )

    if novo_status and status_final != proc["status"]:
        resumo_st = f"Status alterado para {STATUS_LABELS.get(status_final, status_final)}"
        if obs_limpa:
            resumo_st += f" — {obs_limpa}"
        registrar_auditoria(
            conn,
            processo_id,
            int(ator["id"]),
            "STATUS",
            resumo_st,
            {"status_anterior": proc["status"], "status_novo": status_final},
        )
    elif obs_limpa:
        registrar_auditoria(
            conn,
            processo_id,
            int(ator["id"]),
            "OBSERVACAO",
            obs_limpa,
            {},
        )

    sync_processo_fts(conn, processo_id)
    conn.commit()


def buscar_processos(
    conn: sqlite3.Connection,
    usuario: dict,
    *,
    q: str = "",
    status: str = "",
    prioridade: str = "",
    responsavel_id: int | None = None,
    apenas_abertos: bool = False,
    apenas_atrasados: bool = False,
    apenas_retornos: bool = False,
    apenas_urgentes: bool = False,
    limite: int = 150,
) -> list[dict]:
    where: list[str] = ["1=1"]
    params: list[object] = []
    hoje = hoje_iso()

    if usuario["papel"] == "ANALISTA":
        uid = int(usuario["id"])
        where.append(
            """
            (
                p.responsavel_id = ?
                OR p.ultimo_responsavel_id = ?
                OR EXISTS (
                    SELECT 1 FROM auditoria a
                    WHERE a.processo_id = p.id
                      AND (
                          a.usuario_id = ?
                          OR json_extract(a.detalhes_json, '$.responsavel_id') = ?
                          OR json_extract(a.detalhes_json, '$.responsavel_anterior_id') = ?
                      )
                )
            )
            """
        )
        params.extend([uid, uid, uid, uid, uid])

    q_limpa = q.strip()
    if q_limpa:
        fts_q = sanitize_fts_query(q_limpa)
        digitos = re.sub(r"\D", "", q_limpa)
        if fts_q and len(digitos) >= 4:
            where.append(
                "(p.id IN (SELECT rowid FROM processos_fts WHERE processos_fts MATCH ?) OR p.nup_digitos LIKE ?)"
            )
            params.extend([fts_q, f"%{digitos}%"])
        elif fts_q:
            where.append("p.id IN (SELECT rowid FROM processos_fts WHERE processos_fts MATCH ?)")
            params.append(fts_q)

    if status and status in STATUS_LISTA:
        where.append("p.status = ?")
        params.append(status)
    elif apenas_abertos:
        where.append("p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO')")

    if prioridade and prioridade in PRIORIDADES:
        where.append("p.prioridade = ?")
        params.append(prioridade)

    if responsavel_id is not None:
        where.append("p.responsavel_id = ?")
        params.append(int(responsavel_id))

    if apenas_atrasados:
        where.append("p.status != 'CONCLUIDO' AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ?")
        params.append(hoje)

    if apenas_retornos:
        where.append("p.foi_retorno = 1")

    if apenas_urgentes:
        where.append("p.prioridade = 'URGENTE'")

    sql = f"""
        SELECT
            p.id, p.nup, p.nup_digitos, p.assunto, p.resumo_gabinete,
            p.etiqueta_outros_texto, p.trecho_sugerido, p.categoria_interna, p.interessado,
            p.orgao_origem, p.unidade_atual, p.nivel_acesso, p.prioridade, p.status,
            p.prazo, p.responsavel_id, p.ultimo_responsavel_id, p.qtd_entradas,
            p.foi_retorno, p.data_abertura_suite, p.usou_ocr, p.observacao_atual,
            p.criado_em, p.atualizado_em, p.distribuido_em, p.concluido_em,
            r.nome_completo AS responsavel_nome,
            ur.nome_completo AS ultimo_responsavel_nome,
            CASE
                WHEN p.status != 'CONCLUIDO' AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ? THEN 1
                ELSE 0
            END AS esta_atrasado
        FROM processos p
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        LEFT JOIN usuarios ur ON ur.id = p.ultimo_responsavel_id
        WHERE {' AND '.join(where)}
        ORDER BY
            CASE p.prioridade WHEN 'URGENTE' THEN 0 WHEN 'ALTA' THEN 1 ELSE 2 END ASC,
            CASE WHEN p.prazo IS NULL OR p.prazo = '' THEN 1 ELSE 0 END ASC,
            p.prazo ASC,
            p.atualizado_em DESC
        LIMIT ?
    """
    rows = conn.execute(sql, [hoje, *params, limite]).fetchall()
    itens = [dict(r) for r in rows]
    mapa_etiq = mapa_etiquetas_por_processos(conn, [int(it["id"]) for it in itens])
    for it in itens:
        it["etiquetas"] = mapa_etiq.get(int(it["id"]), [])
    return itens


def obter_processo_detalhe(conn: sqlite3.Connection, processo_id: int) -> dict | None:
    hoje = hoje_iso()
    row = conn.execute(
        """
        SELECT
            p.*,
            r.nome_completo AS responsavel_nome,
            ur.nome_completo AS ultimo_responsavel_nome,
            c.nome_completo AS criado_por_nome,
            CASE
                WHEN p.status != 'CONCLUIDO' AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ? THEN 1
                ELSE 0
            END AS esta_atrasado
        FROM processos p
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        LEFT JOIN usuarios ur ON ur.id = p.ultimo_responsavel_id
        LEFT JOIN usuarios c ON c.id = p.criado_por_id
        WHERE p.id = ?
        """,
        (hoje, processo_id),
    ).fetchone()
    if row is None:
        return None

    proc = dict(row)
    arquivos = conn.execute(
        """
        SELECT pa.*, u.nome_completo AS enviado_por_nome
        FROM processo_arquivos pa
        LEFT JOIN usuarios u ON u.id = pa.enviado_por_id
        WHERE pa.processo_id = ?
        ORDER BY pa.versao DESC
        """,
        (processo_id,),
    ).fetchall()
    historico = conn.execute(
        """
        SELECT a.*, u.nome_completo AS usuario_nome
        FROM auditoria a
        LEFT JOIN usuarios u ON u.id = a.usuario_id
        WHERE a.processo_id = ?
        ORDER BY a.id DESC
        """,
        (processo_id,),
    ).fetchall()

    proc["arquivos"] = [dict(a) for a in arquivos]
    proc["historico"] = [dict(h) for h in historico]
    proc["etiquetas"] = obter_etiquetas_processo(conn, processo_id)
    return proc


def obter_arquivo_processo(
    conn: sqlite3.Connection, settings: Settings, processo_id: int, arquivo_id: int | None = None
) -> tuple[dict, Path] | None:
    if arquivo_id is not None:
        row = conn.execute(
            "SELECT * FROM processo_arquivos WHERE id = ? AND processo_id = ?",
            (arquivo_id, processo_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM processo_arquivos WHERE processo_id = ? ORDER BY versao DESC LIMIT 1",
            (processo_id,),
        ).fetchone()
    if row is None:
        return None

    base = settings.pdfs_dir.resolve()
    alvo = (base / row["caminho_relativo"]).resolve()
    if not str(alvo).startswith(str(base)) or not alvo.exists():
        return None
    return dict(row), alvo


def obter_resumo_painel(conn: sqlite3.Connection) -> dict:
    hoje_dt = agora_local().date()
    hoje = hoje_dt.isoformat()
    em_48h = (hoje_dt + timedelta(days=2)).isoformat()
    row = conn.execute(
        """
        SELECT
            SUM(CASE WHEN status = 'AGUARDANDO_DISTRIBUICAO' THEN 1 ELSE 0 END) AS aguardando_distribuicao,
            SUM(CASE WHEN status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') THEN 1 ELSE 0 END) AS em_andamento,
            SUM(CASE WHEN status != 'CONCLUIDO' AND prioridade = 'URGENTE' THEN 1 ELSE 0 END) AS urgentes_abertos,
            SUM(CASE WHEN status != 'CONCLUIDO' AND prazo IS NOT NULL AND prazo != '' AND prazo < ? THEN 1 ELSE 0 END) AS atrasados,
            SUM(CASE WHEN status != 'CONCLUIDO' AND prazo IS NOT NULL AND prazo != '' AND prazo >= ? AND prazo <= ? THEN 1 ELSE 0 END) AS vencendo_48h,
            SUM(CASE WHEN substr(criado_em, 1, 10) = ? THEN 1 ELSE 0 END) AS entradas_hoje,
            SUM(CASE WHEN status = 'CONCLUIDO' AND substr(COALESCE(concluido_em, ''), 1, 10) = ? THEN 1 ELSE 0 END) AS concluidos_hoje,
            SUM(CASE WHEN status != 'CONCLUIDO' AND foi_retorno = 1 THEN 1 ELSE 0 END) AS retornos_abertos
        FROM processos
        """,
        (hoje, hoje, em_48h, hoje, hoje),
    ).fetchone()
    return {k: int(row[k] or 0) for k in row.keys()} if row else {}


def listar_auditoria_recente(conn: sqlite3.Connection, limite: int = 120) -> list[dict]:
    rows = conn.execute(
        """
        SELECT a.*, u.nome_completo AS usuario_nome, p.nup AS processo_nup
        FROM auditoria a
        LEFT JOIN usuarios u ON u.id = a.usuario_id
        LEFT JOIN processos p ON p.id = a.processo_id
        ORDER BY a.id DESC
        LIMIT ?
        """,
        (limite,),
    ).fetchall()
    return [dict(r) for r in rows]
