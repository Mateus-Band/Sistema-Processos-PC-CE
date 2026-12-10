from __future__ import annotations

import asyncio
import logging
import smtplib
import sqlite3
import threading
from email.message import EmailMessage

from sistema_policia.config import Settings
from sistema_policia.db import agora_iso, hoje_iso

logger = logging.getLogger(__name__)


class NotificationBroker:
    """Broker em memória para empurrar notificações SSE em tempo real na rede local."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[int, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict]]]] = {}

    def inscrever(
        self, usuario_id: int, loop: asyncio.AbstractEventLoop
    ) -> asyncio.Queue[dict]:
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=50)
        with self._lock:
            self._subscribers.setdefault(usuario_id, set()).add((loop, queue))
        return queue

    def desinscrever(
        self, usuario_id: int, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[dict]
    ) -> None:
        with self._lock:
            subs = self._subscribers.get(usuario_id)
            if not subs:
                return
            subs.discard((loop, queue))
            if not subs:
                self._subscribers.pop(usuario_id, None)

    def publicar(self, usuario_id: int, payload: dict) -> None:
        with self._lock:
            destinos = list(self._subscribers.get(usuario_id, ()))
        for loop, queue in destinos:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(self._put_drop_oldest, queue, payload)
            except RuntimeError:
                continue

    @staticmethod
    def _put_drop_oldest(queue: asyncio.Queue[dict], payload: dict) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(payload)
        except asyncio.QueueFull:
            pass


def enviar_email_smtp(settings: Settings, destinatario: str, assunto: str, corpo: str) -> bool:
    """Envia e-mail institucional via SMTP interno quando habilitado."""
    if not settings.smtp_enabled or not settings.smtp_host or not destinatario:
        return False

    msg = EmailMessage()
    msg["Subject"] = assunto
    msg["From"] = settings.smtp_from or settings.smtp_user or "gabinete-suite@pcce.local"
    msg["To"] = destinatario
    msg.set_content(corpo)

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as client:
            if settings.smtp_tls:
                client.starttls()
            if settings.smtp_user:
                client.login(settings.smtp_user, settings.smtp_password)
            client.send_message(msg)
        return True
    except Exception:
        logger.warning("Falha ao enviar e-mail SMTP para %s", destinatario, exc_info=True)
        return False


def contar_nao_lidas(conn: sqlite3.Connection, usuario_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM notificacoes WHERE usuario_id = ? AND lida = 0",
        (usuario_id,),
    ).fetchone()
    return int(row[0]) if row else 0


def listar_notificacoes(
    conn: sqlite3.Connection,
    usuario_id: int,
    apenas_nao_lidas: bool = False,
    limite: int = 50,
) -> list[dict]:
    sql = """
        SELECT n.id, n.usuario_id, n.processo_id, n.tipo, n.titulo, n.mensagem, n.nivel, n.requer_acao, n.lida, n.lida_em, n.criado_em,
               p.nup AS processo_nup, p.prioridade AS processo_prioridade
        FROM notificacoes n
        LEFT JOIN processos p ON p.id = n.processo_id
        WHERE n.usuario_id = ?
    """
    params: list[object] = [usuario_id]
    if apenas_nao_lidas:
        sql += " AND n.lida = 0"
    sql += " ORDER BY n.id DESC LIMIT ?"
    params.append(limite)
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def marcar_lida(conn: sqlite3.Connection, usuario_id: int, notificacao_id: int) -> None:
    conn.execute(
        """
        UPDATE notificacoes
        SET lida = 1, lida_em = COALESCE(NULLIF(lida_em, ''), ?)
        WHERE id = ? AND usuario_id = ?
        """,
        (agora_iso(), notificacao_id, usuario_id),
    )
    conn.commit()


def marcar_todas_lidas(conn: sqlite3.Connection, usuario_id: int) -> None:
    conn.execute(
        """
        UPDATE notificacoes
        SET lida = 1, lida_em = ?
        WHERE usuario_id = ? AND lida = 0
        """,
        (agora_iso(), usuario_id),
    )
    conn.commit()


def limpar_notificacoes_lidas_antigas(
    conn: sqlite3.Connection,
    *,
    hoje: str | None = None,
    commit: bool = True,
) -> int:
    """Remove notificações já lidas cuja leitura (ou criação legada) ocorreu em dia anterior."""
    data_hoje = hoje or hoje_iso()
    cur = conn.execute(
        """
        DELETE FROM notificacoes
        WHERE lida = 1
          AND substr(COALESCE(NULLIF(lida_em, ''), criado_em), 1, 10) < ?
        """,
        (data_hoje,),
    )
    removidas = int(cur.rowcount or 0)
    if commit and removidas > 0:
        conn.commit()
    return removidas


def limpar_notificacoes_lidas_usuario(
    conn: sqlite3.Connection,
    usuario_id: int,
) -> int:
    """Remove manualmente todas as notificações já lidas de um usuário."""
    cur = conn.execute(
        "DELETE FROM notificacoes WHERE usuario_id = ? AND lida = 1",
        (usuario_id,),
    )
    removidas = int(cur.rowcount or 0)
    if removidas > 0:
        conn.commit()
    return removidas


def criar_notificacao(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    usuario_id: int,
    processo_id: int | None,
    tipo: str,
    titulo: str,
    mensagem: str,
    broker: NotificationBroker | None = None,
    enviar_email: bool = False,
    prioridade: str = "NORMAL",
    nivel: str = "INFO",
    requer_acao: bool = False,
    evento: str = "notificacao",
) -> int:
    agora = agora_iso()
    cur = conn.execute(
        """
        INSERT INTO notificacoes (usuario_id, processo_id, tipo, titulo, mensagem, nivel, requer_acao, lida, criado_em)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (usuario_id, processo_id, tipo, titulo, mensagem, nivel, 1 if requer_acao else 0, agora),
    )
    notif_id = int(cur.lastrowid)
    nao_lidas = contar_nao_lidas(conn, usuario_id)

    if broker is not None:
        broker.publicar(
            usuario_id,
            {
                "id": notif_id,
                "evento": evento,
                "processo_id": processo_id,
                "tipo": tipo,
                "titulo": titulo,
                "mensagem": mensagem,
                "prioridade": prioridade,
                "nivel": nivel,
                "requer_acao": bool(requer_acao),
                "criado_em": agora,
                "nao_lidas": nao_lidas,
            },
        )

    if enviar_email and settings.smtp_enabled:
        row = conn.execute("SELECT email FROM usuarios WHERE id = ? AND ativo = 1", (usuario_id,)).fetchone()
        dest_email = row["email"] if row else ""
        if dest_email:
            t = threading.Thread(
                target=enviar_email_smtp,
                args=(settings, dest_email, f"[PCCE-GABDG] {titulo}", mensagem),
                daemon=True,
            )
            t.start()

    return notif_id
