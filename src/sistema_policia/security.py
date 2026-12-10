from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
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
            u.is_principal,
            u.precisa_trocar_senha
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


def revogar_todas_sessoes_usuario(
    conn: sqlite3.Connection,
    usuario_id: int,
    *,
    exceto_token_hash: str | None = None,
) -> None:
    """Remove sessões ativas de um usuário (opcionalmente preservando a sessão atual)."""
    if exceto_token_hash:
        conn.execute(
            "DELETE FROM sessoes WHERE usuario_id = ? AND token_hash != ?",
            (usuario_id, exceto_token_hash),
        )
    else:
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
    exigir_troca = 1 if settings.force_password_change_first_login else 0
    conn.execute(
        """
        INSERT INTO usuarios (
            username, nome_completo, email, senha_hash, papel,
            disponibilidade, ativo, is_principal, precisa_trocar_senha, criado_em
        )
        VALUES (?, ?, ?, ?, 'ADMIN', 'ATIVO', 1, 1, ?, ?)
        """,
        (
            settings.admin_username.strip().lower(),
            settings.admin_nome_completo,
            "",
            hash_password(settings.admin_initial_password),
            exigir_troca,
            agora_iso(),
        ),
    )
    conn.commit()


class LoginRateLimiter:
    """Limitador em memória para proteger /login contra tentativas repetidas (força bruta)."""

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: int = 900,
        lockout_seconds: int = 300,
    ) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_seconds = max(1, int(window_seconds))
        self.lockout_seconds = max(1, int(lockout_seconds))
        self._lock = threading.Lock()
        self._falhas_chave: dict[tuple[str, str], list[float]] = {}
        self._falhas_ip: dict[str, list[float]] = {}
        self._bloqueado_ate: dict[tuple[str, str], float] = {}
        self._ip_bloqueado_ate: dict[str, float] = {}

    def verificar_bloqueio(self, ip: str, username: str) -> int:
        agora = time.monotonic()
        ip_norm = (ip or "desconhecido").strip()
        user_norm = (username or "").strip().lower()
        chave = (ip_norm, user_norm)
        with self._lock:
            ate_ip = self._ip_bloqueado_ate.get(ip_norm, 0.0)
            ate_ch = self._bloqueado_ate.get(chave, 0.0)
            ate = max(ate_ip, ate_ch)
            if ate > agora:
                return max(1, int(ate - agora) + 1)
            if ip_norm in self._ip_bloqueado_ate and ate_ip <= agora:
                self._ip_bloqueado_ate.pop(ip_norm, None)
            if chave in self._bloqueado_ate and ate_ch <= agora:
                self._bloqueado_ate.pop(chave, None)
            return 0

    def registrar_falha(self, ip: str, username: str) -> int:
        agora = time.monotonic()
        corte = agora - self.window_seconds
        ip_norm = (ip or "desconhecido").strip()
        user_norm = (username or "").strip().lower()
        chave = (ip_norm, user_norm)
        with self._lock:
            hist_ch = [t for t in self._falhas_chave.get(chave, []) if t > corte]
            hist_ch.append(agora)
            self._falhas_chave[chave] = hist_ch

            hist_ip = [t for t in self._falhas_ip.get(ip_norm, []) if t > corte]
            hist_ip.append(agora)
            self._falhas_ip[ip_norm] = hist_ip

            bloqueado = 0
            if len(hist_ch) >= self.max_attempts:
                self._bloqueado_ate[chave] = agora + self.lockout_seconds
                self._falhas_chave.pop(chave, None)
                bloqueado = self.lockout_seconds
            if len(hist_ip) >= self.max_attempts * 3:
                self._ip_bloqueado_ate[ip_norm] = agora + self.lockout_seconds
                self._falhas_ip.pop(ip_norm, None)
                bloqueado = self.lockout_seconds
            return bloqueado

    def limpar_sucesso(self, ip: str, username: str) -> None:
        ip_norm = (ip or "desconhecido").strip()
        user_norm = (username or "").strip().lower()
        chave = (ip_norm, user_norm)
        with self._lock:
            self._falhas_chave.pop(chave, None)
            self._bloqueado_ate.pop(chave, None)
