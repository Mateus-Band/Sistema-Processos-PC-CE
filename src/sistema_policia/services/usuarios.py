from __future__ import annotations

import json
import sqlite3

from sistema_policia.db import agora_iso
from sistema_policia.security import hash_password, revogar_todas_sessoes_usuario

PAPEIS_VALIDOS = ("ADMIN", "CATALOGADOR", "ANALISTA")
PAPEL_LABELS = {
    "ADMIN": "Administrador",
    "CATALOGADOR": "Catalogador",
    "ANALISTA": "Analista",
}
DISPONIBILIDADES_VALIDAS = ("ATIVO", "FERIAS", "AFASTADO")
MIN_PASSWORD_LENGTH = 8


def listar_usuarios(conn: sqlite3.Connection, apenas_ativos: bool = False) -> list[dict]:
    sql = """
        SELECT id, username, nome_completo, email, papel, disponibilidade, ativo, is_principal, precisa_trocar_senha, criado_em
        FROM usuarios
    """
    if apenas_ativos:
        sql += " WHERE ativo = 1"
    sql += " ORDER BY CASE papel WHEN 'ADMIN' THEN 0 WHEN 'CATALOGADOR' THEN 1 ELSE 2 END, is_principal DESC, nome_completo ASC"
    return [dict(r) for r in conn.execute(sql).fetchall()]


def obter_usuario(conn: sqlite3.Connection, usuario_id: int) -> dict | None:
    row = conn.execute(
        """
        SELECT id, username, nome_completo, email, papel, disponibilidade, ativo, is_principal, precisa_trocar_senha, criado_em
        FROM usuarios WHERE id = ?
        """,
        (usuario_id,),
    ).fetchone()
    return dict(row) if row else None


def criar_usuario(
    conn: sqlite3.Connection,
    *,
    username: str,
    nome_completo: str,
    senha: str,
    papel: str,
    email: str = "",
    disponibilidade: str = "ATIVO",
    precisa_trocar_senha: bool = False,
    ator_id: int | None = None,
) -> int:
    username_limpo = username.strip().lower()
    nome_limpo = nome_completo.strip()
    papel_limpo = papel.strip().upper()
    disp_limpa = disponibilidade.strip().upper()

    if not username_limpo or len(username_limpo) < 3:
        raise ValueError("O login de usuário deve ter ao menos 3 caracteres.")
    if not nome_limpo:
        raise ValueError("O nome completo é obrigatório.")
    if len(senha) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"A senha deve ter pelo menos {MIN_PASSWORD_LENGTH} caracteres.")
    if papel_limpo not in PAPEIS_VALIDOS:
        raise ValueError(f"Papel inválido: {papel_limpo}")
    if disp_limpa not in DISPONIBILIDADES_VALIDAS:
        raise ValueError(f"Disponibilidade inválida: {disp_limpa}")

    existente = conn.execute("SELECT id FROM usuarios WHERE username = ?", (username_limpo,)).fetchone()
    if existente:
        raise ValueError(f"Já existe um usuário com o login '{username_limpo}'.")

    agora = agora_iso()
    cur = conn.execute(
        """
        INSERT INTO usuarios (
            username, nome_completo, email, senha_hash, papel,
            disponibilidade, ativo, precisa_trocar_senha, criado_em
        )
        VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (
            username_limpo,
            nome_limpo,
            email.strip(),
            hash_password(senha),
            papel_limpo,
            disp_limpa,
            1 if precisa_trocar_senha else 0,
            agora,
        ),
    )
    novo_id = int(cur.lastrowid)
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'CRIAR_USUARIO', ?, ?, ?)
        """,
        (
            ator_id,
            f"Usuário criado: {nome_limpo} ({username_limpo}) [{papel_limpo}]",
            json.dumps({"usuario_alvo_id": novo_id, "papel": papel_limpo}),
            agora,
        ),
    )
    conn.commit()
    return novo_id


def atualizar_disponibilidade(
    conn: sqlite3.Connection,
    usuario_id: int,
    disponibilidade: str,
    ator_id: int | None = None,
) -> None:
    disp_limpa = disponibilidade.strip().upper()
    if disp_limpa not in DISPONIBILIDADES_VALIDAS:
        raise ValueError(f"Disponibilidade inválida: {disp_limpa}")
    alvo = obter_usuario(conn, usuario_id)
    if not alvo:
        raise ValueError("Usuário não encontrado.")

    agora = agora_iso()
    conn.execute("UPDATE usuarios SET disponibilidade = ? WHERE id = ?", (disp_limpa, usuario_id))
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'DISPONIBILIDADE', ?, ?, ?)
        """,
        (
            ator_id,
            f"Disponibilidade de {alvo['nome_completo']} alterada para {disp_limpa}",
            json.dumps({"usuario_alvo_id": usuario_id, "disponibilidade": disp_limpa}),
            agora,
        ),
    )
    conn.commit()


def alternar_ativo_usuario(
    conn: sqlite3.Connection,
    usuario_id: int,
    ativo: bool,
    ator_id: int | None = None,
) -> None:
    if ator_id is not None and ator_id == usuario_id and not ativo:
        raise ValueError("Você não pode desativar sua própria conta.")
    alvo = obter_usuario(conn, usuario_id)
    if not alvo:
        raise ValueError("Usuário não encontrado.")
    if int(alvo.get("is_principal") or 0) == 1 and not ativo:
        raise ValueError("O administrador principal não pode ser desativado.")

    agora = agora_iso()
    conn.execute("UPDATE usuarios SET ativo = ? WHERE id = ?", (1 if ativo else 0, usuario_id))
    if not ativo:
        revogar_todas_sessoes_usuario(conn, usuario_id)

    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'STATUS_USUARIO', ?, ?, ?)
        """,
        (
            ator_id,
            f"Usuário {alvo['nome_completo']} {'reativado' if ativo else 'desativado'}",
            json.dumps({"usuario_alvo_id": usuario_id, "ativo": ativo}),
            agora,
        ),
    )
    conn.commit()


def alterar_papel_usuario(
    conn: sqlite3.Connection,
    usuario_id: int,
    novo_papel: str,
    ator_id: int | None = None,
) -> None:
    papel_limpo = novo_papel.strip().upper()
    if papel_limpo not in PAPEIS_VALIDOS:
        raise ValueError(f"Papel inválido: {papel_limpo}")
    if ator_id is not None and ator_id == usuario_id:
        raise ValueError("Você não pode alterar seu próprio papel.")
    alvo = obter_usuario(conn, usuario_id)
    if not alvo:
        raise ValueError("Usuário não encontrado.")
    if int(alvo.get("is_principal") or 0) == 1:
        raise ValueError("O papel do administrador principal não pode ser alterado.")

    agora = agora_iso()
    conn.execute("UPDATE usuarios SET papel = ? WHERE id = ?", (papel_limpo, usuario_id))
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'ALTERAR_PAPEL', ?, ?, ?)
        """,
        (
            ator_id,
            f"Papel de {alvo['nome_completo']} alterado para {PAPEL_LABELS.get(papel_limpo, papel_limpo)}",
            json.dumps({"usuario_alvo_id": usuario_id, "papel_anterior": alvo["papel"], "papel_novo": papel_limpo}),
            agora,
        ),
    )
    conn.commit()


def redefinir_senha(
    conn: sqlite3.Connection,
    usuario_id: int,
    nova_senha: str,
    ator_id: int | None = None,
    *,
    manter_token_hash: str | None = None,
    exigir_troca_proximo_login: bool = False,
) -> None:
    if len(nova_senha) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"A nova senha deve ter pelo menos {MIN_PASSWORD_LENGTH} caracteres.")
    alvo = obter_usuario(conn, usuario_id)
    if not alvo:
        raise ValueError("Usuário não encontrado.")
    if int(alvo.get("is_principal") or 0) == 1 and ator_id is not None and ator_id != usuario_id:
        raise ValueError("A senha do administrador principal só pode ser alterada por ele mesmo.")

    agora = agora_iso()
    eh_proprio_usuario = ator_id is not None and ator_id == usuario_id
    nova_flag_troca = 0 if eh_proprio_usuario else (1 if exigir_troca_proximo_login else 0)
    conn.execute(
        "UPDATE usuarios SET senha_hash = ?, precisa_trocar_senha = ? WHERE id = ?",
        (hash_password(nova_senha), nova_flag_troca, usuario_id),
    )
    if eh_proprio_usuario:
        revogar_todas_sessoes_usuario(conn, usuario_id, exceto_token_hash=manter_token_hash)
    else:
        revogar_todas_sessoes_usuario(conn, usuario_id)

    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (NULL, ?, 'REDEFINIR_SENHA', ?, ?, ?)
        """,
        (
            ator_id,
            f"Senha redefinida para {alvo['nome_completo']}",
            json.dumps({"usuario_alvo_id": usuario_id}),
            agora,
        ),
    )
    conn.commit()
