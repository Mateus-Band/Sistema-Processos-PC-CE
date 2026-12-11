from __future__ import annotations

import json
import re
import sqlite3
from datetime import timedelta

from sistema_policia.db import agora_iso, agora_local, hoje_iso, parse_data_entrada, sync_processo_fts

STATUS_DESPACHO_VALIDOS = ("EM_TRANSITO", "RETORNADO")
STATUS_DESPACHO_LABELS = {
    "EM_TRANSITO": "Em Trânsito (Outro Setor)",
    "RETORNADO": "Retornado",
}


def _registrar_auditoria(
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


def _validar_prazo_opcional(prazo: str | None) -> str | None:
    return parse_data_entrada(prazo)


def listar_setores(conn: sqlite3.Connection, apenas_ativos: bool = True) -> list[dict]:
    sql = "SELECT id, nome, sigla, ativo, ordem, criado_em FROM setores_destino"
    if apenas_ativos:
        sql += " WHERE ativo = 1"
    sql += " ORDER BY ordem ASC, nome ASC"
    return [dict(r) for r in conn.execute(sql).fetchall()]


def obter_setor(conn: sqlite3.Connection, setor_id: int) -> dict | None:
    row = conn.execute(
        "SELECT id, nome, sigla, ativo, ordem, criado_em FROM setores_destino WHERE id = ?",
        (setor_id,),
    ).fetchone()
    return dict(row) if row else None


def criar_setor(
    conn: sqlite3.Connection,
    *,
    nome: str,
    sigla: str = "",
    ordem: int = 100,
    ator_id: int | None = None,
) -> int:
    nome_limpo = re.sub(r"\s+", " ", (nome or "").strip())
    if len(nome_limpo) < 2:
        raise ValueError("O nome do setor deve ter pelo menos 2 caracteres.")
    existente = conn.execute(
        "SELECT id FROM setores_destino WHERE lower(nome) = lower(?)",
        (nome_limpo,),
    ).fetchone()
    if existente is not None:
        raise ValueError(f"Já existe um setor chamado '{nome_limpo}'.")

    sigla_limpa = re.sub(r"\s+", " ", (sigla or "").strip()).upper()[:24]
    agora = agora_iso()
    cur = conn.execute(
        """
        INSERT INTO setores_destino (nome, sigla, ativo, ordem, criado_em)
        VALUES (?, ?, 1, ?, ?)
        """,
        (nome_limpo, sigla_limpa, int(ordem), agora),
    )
    novo_id = int(cur.lastrowid)
    _registrar_auditoria(
        conn,
        None,
        ator_id,
        "CRIAR_SETOR",
        f"Setor de despacho criado: {nome_limpo}",
        {"setor_id": novo_id, "nome": nome_limpo, "sigla": sigla_limpa},
    )
    conn.commit()
    return novo_id


def atualizar_setor(
    conn: sqlite3.Connection,
    setor_id: int,
    *,
    nome: str,
    sigla: str = "",
    ordem: int = 100,
    ator_id: int | None = None,
) -> None:
    atual = obter_setor(conn, setor_id)
    if atual is None:
        raise ValueError("Setor não encontrado.")

    nome_limpo = re.sub(r"\s+", " ", (nome or "").strip())
    if len(nome_limpo) < 2:
        raise ValueError("O nome do setor deve ter pelo menos 2 caracteres.")

    duplicado = conn.execute(
        "SELECT id FROM setores_destino WHERE lower(nome) = lower(?) AND id != ?",
        (nome_limpo, setor_id),
    ).fetchone()
    if duplicado is not None:
        raise ValueError(f"Já existe outro setor chamado '{nome_limpo}'.")

    sigla_limpa = re.sub(r"\s+", " ", (sigla or "").strip()).upper()[:24]
    conn.execute(
        """
        UPDATE setores_destino SET nome = ?, sigla = ?, ordem = ?
        WHERE id = ?
        """,
        (nome_limpo, sigla_limpa, int(ordem), setor_id),
    )
    _registrar_auditoria(
        conn,
        None,
        ator_id,
        "EDITAR_SETOR",
        f"Setor atualizado: {nome_limpo}",
        {"setor_id": setor_id, "nome_anterior": atual["nome"], "nome_novo": nome_limpo},
    )
    conn.commit()


def alternar_ativo_setor(
    conn: sqlite3.Connection,
    setor_id: int,
    ativo: bool,
    ator_id: int | None = None,
) -> None:
    atual = obter_setor(conn, setor_id)
    if atual is None:
        raise ValueError("Setor não encontrado.")
    conn.execute(
        "UPDATE setores_destino SET ativo = ? WHERE id = ?",
        (1 if ativo else 0, setor_id),
    )
    _registrar_auditoria(
        conn,
        None,
        ator_id,
        "STATUS_SETOR",
        f"Setor '{atual['nome']}' {'reativado' if ativo else 'desativado'}",
        {"setor_id": setor_id, "ativo": ativo},
    )
    conn.commit()


def excluir_setor(
    conn: sqlite3.Connection,
    setor_id: int,
    ator_id: int | None = None,
) -> str:
    """Remove definitivamente um setor preservando o nome no histórico de despachos e processos."""
    atual = obter_setor(conn, setor_id)
    if atual is None:
        raise ValueError("Setor não encontrado.")
    conn.execute("UPDATE processos SET origem_setor_id = NULL WHERE origem_setor_id = ?", (setor_id,))
    conn.execute("DELETE FROM setores_destino WHERE id = ?", (setor_id,))
    _registrar_auditoria(
        conn,
        None,
        ator_id,
        "EXCLUIR_SETOR",
        f"Setor removido: {atual['nome']}",
        {
            "setor_id": setor_id,
            "nome": atual["nome"],
            "sigla": atual["sigla"],
        },
    )
    conn.commit()
    return str(atual["nome"])


def fechar_despachos_abertos_do_processo(
    conn: sqlite3.Connection,
    processo_id: int,
    ator_id: int | None,
    observacao_retorno: str = "",
) -> int:
    agora = agora_iso()
    cur = conn.execute(
        """
        UPDATE despachos_externos
        SET status = 'RETORNADO',
            retornado_por_id = ?,
            retornado_em = ?,
            observacao_retorno = CASE
                WHEN ? != '' THEN ?
                ELSE observacao_retorno
            END
        WHERE processo_id = ? AND status = 'EM_TRANSITO'
        """,
        (ator_id, agora, observacao_retorno.strip(), observacao_retorno.strip(), processo_id),
    )
    conn.execute(
        "DELETE FROM alertas_prazo_estado WHERE processo_id = ? AND origem = 'DESPACHO'",
        (processo_id,),
    )
    return int(cur.rowcount or 0)


def registrar_despacho_externo(
    conn: sqlite3.Connection,
    *,
    processo_id: int,
    setor_id: int,
    anotacao: str,
    prazo_retorno: str | None = None,
    ator_id: int,
) -> int:
    proc = conn.execute(
        "SELECT id, nup, status FROM processos WHERE id = ?",
        (processo_id,),
    ).fetchone()
    if proc is None:
        raise ValueError("Processo não encontrado.")

    setor = obter_setor(conn, setor_id)
    if setor is None or not setor["ativo"]:
        raise ValueError("Selecione um setor de destino válido e ativo.")

    anot_limpa = (anotacao or "").strip()
    if len(anot_limpa) < 3:
        raise ValueError("A anotação/detalhamento do despacho é obrigatória (mín. 3 caracteres).")

    prazo_ok = _validar_prazo_opcional(prazo_retorno)
    agora = agora_iso()

    fechar_despachos_abertos_do_processo(
        conn,
        processo_id,
        ator_id,
        f"Substituído por novo despacho para {setor['nome']}",
    )

    cur = conn.execute(
        """
        INSERT INTO despachos_externos (
            processo_id, setor_id, setor_nome_snapshot, anotacao, prazo_retorno,
            status, despachado_por_id, despachado_em
        ) VALUES (?, ?, ?, ?, ?, 'EM_TRANSITO', ?, ?)
        """,
        (processo_id, setor_id, setor["nome"], anot_limpa, prazo_ok, ator_id, agora),
    )
    despacho_id = int(cur.lastrowid)

    conn.execute(
        """
        UPDATE processos
        SET status = 'AGUARDANDO_RETORNO',
            observacao_atual = ?,
            atualizado_em = ?,
            concluido_em = NULL
        WHERE id = ?
        """,
        (f"[Despacho -> {setor['nome']}] {anot_limpa}", agora, processo_id),
    )

    resumo_aud = f"Despachado para {setor['nome']}: {anot_limpa}"
    if prazo_ok:
        resumo_aud += f" (Retorno previsto: {prazo_ok})"
    _registrar_auditoria(
        conn,
        processo_id,
        ator_id,
        "DESPACHO_EXTERNO",
        resumo_aud,
        {
            "despacho_id": despacho_id,
            "setor_id": setor_id,
            "setor_nome": setor["nome"],
            "prazo_retorno": prazo_ok,
        },
    )
    sync_processo_fts(conn, processo_id)
    conn.commit()
    return despacho_id


def registrar_retorno_despacho(
    conn: sqlite3.Connection,
    *,
    despacho_id: int,
    ator_id: int,
    observacao_retorno: str = "",
    reabrir_em_analise: bool = True,
) -> dict:
    desp = conn.execute(
        "SELECT * FROM despachos_externos WHERE id = ?",
        (despacho_id,),
    ).fetchone()
    if desp is None:
        raise ValueError("Despacho não encontrado.")
    if desp["status"] != "EM_TRANSITO":
        raise ValueError("Este despacho já teve retorno registrado.")

    processo_id = int(desp["processo_id"])
    proc = conn.execute(
        "SELECT id, nup, status FROM processos WHERE id = ?",
        (processo_id,),
    ).fetchone()
    if proc is None:
        raise ValueError("Processo vinculado não encontrado.")

    agora = agora_iso()
    obs_ret = (observacao_retorno or "").strip()
    conn.execute(
        """
        UPDATE despachos_externos
        SET status = 'RETORNADO',
            retornado_por_id = ?,
            retornado_em = ?,
            observacao_retorno = ?
        WHERE id = ?
        """,
        (ator_id, agora, obs_ret, despacho_id),
    )
    conn.execute(
        "DELETE FROM alertas_prazo_estado WHERE processo_id = ? AND origem = 'DESPACHO'",
        (processo_id,),
    )

    novo_status = str(proc["status"])
    if reabrir_em_analise and proc["status"] == "AGUARDANDO_RETORNO":
        novo_status = "EM_ANALISE"
        conn.execute(
            """
            UPDATE processos
            SET status = 'EM_ANALISE',
                foi_retorno = 1,
                qtd_entradas = qtd_entradas + 1,
                observacao_atual = CASE WHEN ? != '' THEN ? ELSE observacao_atual END,
                atualizado_em = ?
            WHERE id = ?
            """,
            (obs_ret, f"[Retorno de {desp['setor_nome_snapshot']}] {obs_ret}", agora, processo_id),
        )

    resumo_aud = f"Retorno registrado de {desp['setor_nome_snapshot']}"
    if obs_ret:
        resumo_aud += f": {obs_ret}"
    _registrar_auditoria(
        conn,
        processo_id,
        ator_id,
        "RETORNO_DESPACHO",
        resumo_aud,
        {
            "despacho_id": despacho_id,
            "setor_nome": desp["setor_nome_snapshot"],
            "status_processo": novo_status,
        },
    )
    sync_processo_fts(conn, processo_id)
    conn.commit()

    atualizado = conn.execute(
        """
        SELECT d.*, p.nup, COALESCE(s.sigla, '') AS setor_sigla
        FROM despachos_externos d
        JOIN processos p ON p.id = d.processo_id
        LEFT JOIN setores_destino s ON s.id = d.setor_id
        WHERE d.id = ?
        """,
        (despacho_id,),
    ).fetchone()
    return dict(atualizado) if atualizado else {}


def obter_despacho_ativo_processo(conn: sqlite3.Connection, processo_id: int) -> dict | None:
    hoje = hoje_iso()
    row = conn.execute(
        """
        SELECT
            d.*,
            COALESCE(s.sigla, '') AS setor_sigla,
            COALESCE(ud.nome_completo, '') AS despachado_por_nome,
            CASE
                WHEN d.status = 'EM_TRANSITO' AND d.prazo_retorno IS NOT NULL
                     AND d.prazo_retorno != '' AND d.prazo_retorno < ? THEN 1
                ELSE 0
            END AS esta_atrasado
        FROM despachos_externos d
        LEFT JOIN setores_destino s ON s.id = d.setor_id
        LEFT JOIN usuarios ud ON ud.id = d.despachado_por_id
        WHERE d.processo_id = ? AND d.status = 'EM_TRANSITO'
        ORDER BY d.id DESC
        LIMIT 1
        """,
        (hoje, processo_id),
    ).fetchone()
    return dict(row) if row else None


def listar_despachos_processo(conn: sqlite3.Connection, processo_id: int) -> list[dict]:
    hoje = hoje_iso()
    rows = conn.execute(
        """
        SELECT
            d.*,
            COALESCE(s.sigla, '') AS setor_sigla,
            COALESCE(ud.nome_completo, '') AS despachado_por_nome,
            COALESCE(ur.nome_completo, '') AS retornado_por_nome,
            CASE
                WHEN d.status = 'EM_TRANSITO' AND d.prazo_retorno IS NOT NULL
                     AND d.prazo_retorno != '' AND d.prazo_retorno < ? THEN 1
                ELSE 0
            END AS esta_atrasado
        FROM despachos_externos d
        LEFT JOIN setores_destino s ON s.id = d.setor_id
        LEFT JOIN usuarios ud ON ud.id = d.despachado_por_id
        LEFT JOIN usuarios ur ON ur.id = d.retornado_por_id
        WHERE d.processo_id = ?
        ORDER BY d.id DESC
        """,
        (hoje, processo_id),
    ).fetchall()
    return [dict(r) for r in rows]


def listar_despachos(
    conn: sqlite3.Connection,
    *,
    status: str = "EM_TRANSITO",
    setor_id: int | None = None,
    q: str = "",
    prazo_filtro: str = "",
    limite: int = 200,
) -> list[dict]:
    hoje_dt = agora_local().date()
    hoje = hoje_dt.isoformat()
    where: list[str] = ["1=1"]
    params: list[object] = []

    st_norm = (status or "EM_TRANSITO").strip().upper()
    if st_norm in STATUS_DESPACHO_VALIDOS:
        where.append("d.status = ?")
        params.append(st_norm)

    if setor_id is not None:
        where.append("d.setor_id = ?")
        params.append(int(setor_id))

    if prazo_filtro == "vencidos":
        where.append("d.status = 'EM_TRANSITO' AND d.prazo_retorno IS NOT NULL AND d.prazo_retorno != '' AND d.prazo_retorno < ?")
        params.append(hoje)
    elif prazo_filtro == "hoje":
        where.append("d.status = 'EM_TRANSITO' AND d.prazo_retorno = ?")
        params.append(hoje)
    elif prazo_filtro == "3d":
        where.append(
            "d.status = 'EM_TRANSITO' AND d.prazo_retorno IS NOT NULL AND d.prazo_retorno != '' AND d.prazo_retorno >= ? AND d.prazo_retorno <= ?"
        )
        params.extend([hoje, (hoje_dt + timedelta(days=3)).isoformat()])
    elif prazo_filtro == "sem_prazo":
        where.append("(d.prazo_retorno IS NULL OR d.prazo_retorno = '')")

    q_limpa = (q or "").strip()
    if q_limpa:
        like = f"%{q_limpa}%"
        digitos = re.sub(r"\D", "", q_limpa)
        if digitos:
            where.append(
                "(p.nup LIKE ? OR p.nup_digitos LIKE ? OR p.resumo_gabinete LIKE ? OR p.assunto LIKE ? OR d.setor_nome_snapshot LIKE ? OR d.anotacao LIKE ?)"
            )
            params.extend([like, f"%{digitos}%", like, like, like, like])
        else:
            where.append(
                "(p.nup LIKE ? OR p.resumo_gabinete LIKE ? OR p.assunto LIKE ? OR d.setor_nome_snapshot LIKE ? OR d.anotacao LIKE ?)"
            )
            params.extend([like, like, like, like, like])

    sql = f"""
        SELECT
            d.*,
            p.nup,
            p.resumo_gabinete,
            p.assunto,
            p.prioridade,
            p.eh_hc,
            p.origem_tipo,
            p.status AS processo_status,
            p.responsavel_id,
            COALESCE(r.nome_completo, '') AS responsavel_nome,
            COALESCE(ud.nome_completo, '') AS despachado_por_nome,
            COALESCE(ur.nome_completo, '') AS retornado_por_nome,
            COALESCE(s.sigla, '') AS setor_sigla,
            CASE
                WHEN d.status = 'EM_TRANSITO' AND d.prazo_retorno IS NOT NULL
                     AND d.prazo_retorno != '' AND d.prazo_retorno < ? THEN 1
                ELSE 0
            END AS esta_atrasado
        FROM despachos_externos d
        JOIN processos p ON p.id = d.processo_id
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        LEFT JOIN usuarios ud ON ud.id = d.despachado_por_id
        LEFT JOIN usuarios ur ON ur.id = d.retornado_por_id
        LEFT JOIN setores_destino s ON s.id = d.setor_id
        WHERE {' AND '.join(where)}
        ORDER BY
            CASE WHEN d.status = 'EM_TRANSITO' THEN 0 ELSE 1 END ASC,
            p.eh_hc DESC,
            CASE WHEN d.status = 'EM_TRANSITO' AND d.prazo_retorno IS NOT NULL AND d.prazo_retorno != '' THEN 0 ELSE 1 END ASC,
            d.prazo_retorno ASC,
            d.id DESC
        LIMIT ?
    """
    rows = conn.execute(sql, [hoje, *params, int(limite)]).fetchall()
    return [dict(r) for r in rows]


def obter_resumo_despachos(conn: sqlite3.Connection) -> dict:
    hoje_dt = agora_local().date()
    hoje = hoje_dt.isoformat()
    em_48h = (hoje_dt + timedelta(days=2)).isoformat()
    row = conn.execute(
        """
        SELECT
            SUM(CASE WHEN status = 'EM_TRANSITO' THEN 1 ELSE 0 END) AS em_transito,
            SUM(CASE WHEN status = 'EM_TRANSITO' AND prazo_retorno IS NOT NULL AND prazo_retorno != '' AND prazo_retorno < ? THEN 1 ELSE 0 END) AS atrasados,
            SUM(CASE WHEN status = 'EM_TRANSITO' AND prazo_retorno IS NOT NULL AND prazo_retorno != '' AND prazo_retorno >= ? AND prazo_retorno <= ? THEN 1 ELSE 0 END) AS vencendo_48h,
            SUM(CASE WHEN status = 'RETORNADO' THEN 1 ELSE 0 END) AS retornados
        FROM despachos_externos
        """,
        (hoje, hoje, em_48h),
    ).fetchone()
    return {k: int(row[k] or 0) for k in row.keys()} if row else {}
