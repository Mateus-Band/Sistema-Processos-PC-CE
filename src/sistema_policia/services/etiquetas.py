from __future__ import annotations

import json
import re
import sqlite3

from sistema_policia.db import agora_iso, sync_processo_fts

CORES_ETIQUETAS: tuple[tuple[str, str], ...] = (
    ("#1d4ed8", "Azul Institucional"),
    ("#b91c1c", "Vermelho Urgência"),
    ("#7c3aed", "Roxo Saúde"),
    ("#0f766e", "Verde Água"),
    ("#b45309", "Âmbar Contratos"),
    ("#991b1b", "Bordô Corregedoria"),
    ("#334155", "Cinza Ardósia"),
    ("#475569", "Neutro"),
)

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def listar_etiquetas(conn: sqlite3.Connection, apenas_ativas: bool = False) -> list[dict]:
    sql = "SELECT id, nome, cor, sistema, ativo, ordem, criado_em FROM etiquetas"
    if apenas_ativas:
        sql += " WHERE ativo = 1"
    sql += " ORDER BY sistema ASC, ordem ASC, nome ASC"
    return [dict(r) for r in conn.execute(sql).fetchall()]


def obter_etiqueta(conn: sqlite3.Connection, etiqueta_id: int) -> dict | None:
    row = conn.execute(
        "SELECT id, nome, cor, sistema, ativo, ordem, criado_em FROM etiquetas WHERE id = ?",
        (etiqueta_id,),
    ).fetchone()
    return dict(row) if row else None


def _validar_cor(cor: str) -> str:
    limpa = (cor or "#1d4ed8").strip()
    if not _HEX_RE.match(limpa):
        return "#1d4ed8"
    return limpa.lower()


def criar_etiqueta(
    conn: sqlite3.Connection,
    *,
    nome: str,
    cor: str = "#1d4ed8",
    ordem: int = 100,
    ator_id: int | None = None,
) -> int:
    nome_limpo = re.sub(r"\s+", " ", (nome or "").strip())
    if len(nome_limpo) < 2:
        raise ValueError("O nome da etiqueta deve ter pelo menos 2 caracteres.")
    existente = conn.execute(
        "SELECT id FROM etiquetas WHERE lower(nome) = lower(?)",
        (nome_limpo,),
    ).fetchone()
    if existente is not None:
        raise ValueError(f"Já existe uma etiqueta chamada '{nome_limpo}'.")

    cor_ok = _validar_cor(cor)
    agora = agora_iso()
    cur = conn.execute(
        """
        INSERT INTO etiquetas (nome, cor, sistema, ativo, ordem, criado_em)
        VALUES (?, ?, 0, 1, ?, ?)
        """,
        (nome_limpo, cor_ok, int(ordem), agora),
    )
    novo_id = int(cur.lastrowid)
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'CRIAR_ETIQUETA', ?, ?, ?)
        """,
        (
            ator_id,
            f"Etiqueta criada: {nome_limpo}",
            json.dumps({"etiqueta_id": novo_id, "nome": nome_limpo, "cor": cor_ok}),
            agora,
        ),
    )
    conn.commit()
    return novo_id


def atualizar_etiqueta(
    conn: sqlite3.Connection,
    etiqueta_id: int,
    *,
    nome: str,
    cor: str,
    ordem: int = 100,
    ator_id: int | None = None,
) -> None:
    atual = obter_etiqueta(conn, etiqueta_id)
    if atual is None:
        raise ValueError("Etiqueta não encontrada.")

    nome_limpo = re.sub(r"\s+", " ", (nome or "").strip())
    if len(nome_limpo) < 2:
        raise ValueError("O nome da etiqueta deve ter pelo menos 2 caracteres.")
    if atual["sistema"] == 1 and nome_limpo.lower() != atual["nome"].lower():
        raise ValueError("A etiqueta de sistema 'Outros' não pode ser renomeada.")

    duplicada = conn.execute(
        "SELECT id FROM etiquetas WHERE lower(nome) = lower(?) AND id != ?",
        (nome_limpo, etiqueta_id),
    ).fetchone()
    if duplicada is not None:
        raise ValueError(f"Já existe outra etiqueta chamada '{nome_limpo}'.")

    cor_ok = _validar_cor(cor)
    agora = agora_iso()
    renomeou = nome_limpo != atual["nome"]

    conn.execute(
        "UPDATE etiquetas SET nome = ?, cor = ?, ordem = ? WHERE id = ?",
        (nome_limpo, cor_ok, int(ordem), etiqueta_id),
    )
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'EDITAR_ETIQUETA', ?, ?, ?)
        """,
        (
            ator_id,
            f"Etiqueta atualizada: {atual['nome']} -> {nome_limpo}",
            json.dumps({"etiqueta_id": etiqueta_id, "nome": nome_limpo, "cor": cor_ok}),
            agora,
        ),
    )
    if renomeou:
        proc_rows = conn.execute(
            "SELECT processo_id FROM processo_etiquetas WHERE etiqueta_id = ?",
            (etiqueta_id,),
        ).fetchall()
        for r in proc_rows:
            sync_processo_fts(conn, int(r["processo_id"]))
    conn.commit()


def alternar_ativo_etiqueta(
    conn: sqlite3.Connection,
    etiqueta_id: int,
    ativo: bool,
    ator_id: int | None = None,
) -> None:
    atual = obter_etiqueta(conn, etiqueta_id)
    if atual is None:
        raise ValueError("Etiqueta não encontrada.")
    if atual["sistema"] == 1 and not ativo:
        raise ValueError("A etiqueta de sistema 'Outros' não pode ser desativada.")

    agora = agora_iso()
    conn.execute("UPDATE etiquetas SET ativo = ? WHERE id = ?", (1 if ativo else 0, etiqueta_id))
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'STATUS_ETIQUETA', ?, ?, ?)
        """,
        (
            ator_id,
            f"Etiqueta '{atual['nome']}' {'ativada' if ativo else 'desativada'}",
            json.dumps({"etiqueta_id": etiqueta_id, "ativo": ativo}),
            agora,
        ),
    )
    conn.commit()


def excluir_etiqueta(
    conn: sqlite3.Connection,
    etiqueta_id: int,
    ator_id: int | None = None,
) -> str:
    """Remove definitivamente uma etiqueta personalizada e atualiza o FTS5 dos processos afetados."""
    atual = obter_etiqueta(conn, etiqueta_id)
    if atual is None:
        raise ValueError("Etiqueta não encontrada.")
    if atual["sistema"] == 1:
        raise ValueError("A etiqueta de sistema 'Outros' não pode ser removida.")

    afetados = [
        int(r["processo_id"])
        for r in conn.execute(
            "SELECT processo_id FROM processo_etiquetas WHERE etiqueta_id = ?",
            (etiqueta_id,),
        ).fetchall()
    ]

    agora = agora_iso()
    conn.execute("DELETE FROM etiquetas WHERE id = ?", (etiqueta_id,))
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'EXCLUIR_ETIQUETA', ?, ?, ?)
        """,
        (
            ator_id,
            f"Etiqueta removida: {atual['nome']}",
            json.dumps({"etiqueta_id": etiqueta_id, "nome": atual["nome"]}, ensure_ascii=False),
            agora,
        ),
    )
    for pid in afetados:
        sync_processo_fts(conn, pid)
    conn.commit()
    return str(atual["nome"])


def definir_etiquetas_processo(
    conn: sqlite3.Connection,
    processo_id: int,
    etiqueta_ids: list[int],
    outros_texto: str = "",
) -> None:
    ids_unicos = sorted({int(eid) for eid in etiqueta_ids if int(eid) > 0})
    conn.execute("DELETE FROM processo_etiquetas WHERE processo_id = ?", (processo_id,))

    tem_outros = False
    if ids_unicos:
        placeholders = ",".join("?" for _ in ids_unicos)
        rows = conn.execute(
            f"SELECT id, nome FROM etiquetas WHERE id IN ({placeholders})",
            ids_unicos,
        ).fetchall()
        for r in rows:
            conn.execute(
                "INSERT INTO processo_etiquetas (processo_id, etiqueta_id) VALUES (?, ?)",
                (processo_id, int(r["id"])),
            )
            if str(r["nome"]).strip().lower() == "outros":
                tem_outros = True

    texto_final = (outros_texto or "").strip() if tem_outros else ""
    conn.execute(
        "UPDATE processos SET etiqueta_outros_texto = ? WHERE id = ?",
        (texto_final, processo_id),
    )


def obter_etiquetas_processo(conn: sqlite3.Connection, processo_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT e.id, e.nome, e.cor, e.sistema
        FROM processo_etiquetas pe
        JOIN etiquetas e ON e.id = pe.etiqueta_id
        WHERE pe.processo_id = ?
        ORDER BY e.sistema ASC, e.ordem ASC, e.nome ASC
        """,
        (processo_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def mapa_etiquetas_por_processos(
    conn: sqlite3.Connection, processo_ids: list[int]
) -> dict[int, list[dict]]:
    if not processo_ids:
        return {}
    ids_unicos = sorted({int(pid) for pid in processo_ids})
    placeholders = ",".join("?" for _ in ids_unicos)
    rows = conn.execute(
        f"""
        SELECT pe.processo_id, e.id, e.nome, e.cor, e.sistema
        FROM processo_etiquetas pe
        JOIN etiquetas e ON e.id = pe.etiqueta_id
        WHERE pe.processo_id IN ({placeholders})
        ORDER BY e.sistema ASC, e.ordem ASC, e.nome ASC
        """,
        ids_unicos,
    ).fetchall()
    mapa: dict[int, list[dict]] = {pid: [] for pid in ids_unicos}
    for r in rows:
        mapa[int(r["processo_id"])].append(
            {
                "id": int(r["id"]),
                "nome": r["nome"],
                "cor": r["cor"],
                "sistema": int(r["sistema"]),
            }
        )
    return mapa
