from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timedelta

from sistema_policia.config import Settings
from sistema_policia.db import TZ_FORTALEZA, agora_iso, agora_local


def hash_password(password: str) -> str:
    """Gera hash seguro usando scrypt com salt aleatório."""
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifica senha contra hash scrypt em tempo constante."""
    try:
        algo, salt_hex, dk_hex = stored_hash.split("$", 2)
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    salt = bytes.fromhex(salt_hex)
    expected = bytes.fromhex(dk_hex)
    candidate = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
    return hmac.compare_digest(candidate, expected)


def hash_token(raw_token: str) -> str:
    """Calcula SHA-256 do token de sessão para persistência segura."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def criar_sessao(conn: sqlite3.Connection, usuario_id: int, ttl_hours: int) -> tuple[str, str]:
    """Cria sessão server-side e retorna (raw_token, csrf_token)."""
    agora = agora_local()
    expira = (agora + timedelta(hours=ttl_hours)).isoformat()
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(24)

    conn.execute("DELETE FROM sessoes WHERE expira_em <= ?", (agora.isoformat(),))
    conn.execute(
        """
        INSERT INTO sessoes (token_hash, usuario_id, csrf_token, criado_em, expira_em)
        VALUES (?, ?, ?, ?, ?)
        """,
        (hash_token(raw_token), usuario_id, csrf_token, agora.isoformat(), expira),
    )
    conn.commit()
    return raw_token, csrf_token


def obter_sessao_usuario(conn: sqlite3.Connection, raw_token: str | None) -> dict | None:
    """Recupera sessão válida e usuário ativo correspondente."""
    if not raw_token:
        return None
    token_hash = hash_token(raw_token)
    row = conn.execute(
        """
        SELECT
            s.token_hash,
            s.csrf_token,
            s.expira_em,
            u.id,
            u.username,
            u.nome_completo,
            u.email,
            u.papel,
            u.disponibilidade,
            u.ativo,
            u.is_principal
        FROM sessoes s
        JOIN usuarios u ON u.id = s.usuario_id
        WHERE s.token_hash = ?
        """,
        (token_hash,),
    ).fetchone()
    if row is None:
        return None

    expira = datetime.fromisoformat(row["expira_em"])
    if expira.tzinfo is None:
        expira = expira.replace(tzinfo=TZ_FORTALEZA)
    if expira <= agora_local() or not row["ativo"]:
        conn.execute("DELETE FROM sessoes WHERE token_hash = ?", (token_hash,))
        conn.commit()
        return None

    return dict(row)


def revogar_sessao(conn: sqlite3.Connection, raw_token: str | None) -> None:
    """Remove a sessão associada ao token fornecido."""
    if not raw_token:
        return
    conn.execute("DELETE FROM sessoes WHERE token_hash = ?", (hash_token(raw_token),))
    conn.commit()


def revogar_todas_sessoes_usuario(conn: sqlite3.Connection, usuario_id: int) -> None:
    """Remove todas as sessões ativas de um usuário."""
    conn.execute("DELETE FROM sessoes WHERE usuario_id = ?", (usuario_id,))


def verificar_csrf(sessao_csrf: str | None, form_csrf: str | None) -> bool:
    """Valida token CSRF em tempo constante."""
    if not sessao_csrf or not form_csrf:
        return False
    return hmac.compare_digest(sessao_csrf, form_csrf)


def garantir_admin_inicial(conn: sqlite3.Connection, settings: Settings) -> None:
    """Cria o usuário ADMIN inicial caso não exista nenhum usuário cadastrado."""
    count = conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]
    if count > 0:
        return
    conn.execute(
        """
        INSERT INTO usuarios (username, nome_completo, email, senha_hash, papel, disponibilidade, ativo, is_principal, criado_em)
        VALUES (?, ?, ?, ?, 'ADMIN', 'ATIVO', 1, 1, ?)
        """,
        (
            settings.admin_username.strip().lower(),
            settings.admin_nome_completo,
            "",
            hash_password(settings.admin_initial_password),
            agora_iso(),
        ),
    )
    conn.commit()
