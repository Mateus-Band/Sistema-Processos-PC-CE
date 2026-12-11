from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, time, timedelta

from sistema_policia.config import Settings
from sistema_policia.db import TZ_FORTALEZA, agora_local, sync_processo_fts
from sistema_policia.services.notificacoes import (
    NotificationBroker,
    criar_notificacao,
    limpar_notificacoes_lidas_antigas,
)

ORIGENS_ALERTA = ("PROCESSO", "DESPACHO")
OPCOES_SONECA = {
    "2h": ("2 horas", timedelta(hours=2)),
    "4h": ("4 horas", timedelta(hours=4)),
    "amanha": ("até amanhã (08h)", None),
}


def _parse_iso_dt(valor: str | None) -> datetime | None:
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(valor)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ_FORTALEZA)
    return dt


def _formatar_data_curta(prazo: str | None) -> str:
    if not prazo or len(prazo) < 10:
        return "—"
    yyyy, mm, dd = prazo[:10].split("-")
    return f"{dd}/{mm}/{yyyy}"


def _descrever_prazo_alerta(diff_days: int, prazo_str: str, prefixo_retorno: str = "") -> str:
    data_br = _formatar_data_curta(prazo_str)
    alvo = f"{prefixo_retorno} " if prefixo_retorno else ""
    if diff_days < 0:
        dias = abs(diff_days)
        return f"Prazo {alvo}ATRASADO há {dias} dia(s) ({data_br})"
    if diff_days == 0:
        return f"Prazo {alvo}vence HOJE ({data_br})"
    if diff_days == 1:
        return f"Prazo {alvo}vence AMANHÃ ({data_br})"
    return f"Prazo {alvo}vence em {diff_days} dias ({data_br})"


def avaliar_alertas_ativos_usuario(
    conn: sqlite3.Connection,
    usuario: dict,
    agora: datetime | None = None,
) -> list[dict]:
    """Avalia prazos próximos/vencidos e urgências ativos para um usuário (respeitando sonecas)."""
    if not usuario or not usuario.get("ativo", 1):
        return []

    agora_dt = agora or agora_local()
    if agora_dt.tzinfo is None:
        agora_dt = agora_dt.replace(tzinfo=TZ_FORTALEZA)
    hoje = agora_dt.date()
    limite_24h_iso = (agora_dt - timedelta(hours=24)).isoformat()

    uid = int(usuario["id"])
    is_admin = usuario.get("papel") == "ADMIN"

    estados: dict[tuple[int, str], dict] = {}
    for st in conn.execute(
        "SELECT * FROM alertas_prazo_estado WHERE usuario_id = ?",
        (uid,),
    ).fetchall():
        estados[(int(st["processo_id"]), str(st["origem"]))] = dict(st)

    alertas: list[dict] = []

    # 1. Alertas de Processos (prazos gerais + urgências)
    procs = conn.execute(
        """
        SELECT
            p.id, p.nup, p.assunto, p.resumo_gabinete, p.prioridade, p.eh_hc, p.status,
            p.prazo, p.responsavel_id, p.criado_em,
            COALESCE(r.nome_completo, '') AS responsavel_nome
        FROM processos p
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        WHERE p.status != 'CONCLUIDO'
          AND (p.responsavel_id = ? OR ?)
        """,
        (uid, 1 if is_admin else 0),
    ).fetchall()

    for p in procs:
        pid = int(p["id"])
        eh_responsavel = p["responsavel_id"] is not None and int(p["responsavel_id"]) == uid
        eh_adm_mon = is_admin and not eh_responsavel

        prazo_str = (p["prazo"] or "").strip()
        diff_days: int | None = None
        if prazo_str:
            try:
                diff_days = (date.fromisoformat(prazo_str[:10]) - hoje).days
            except ValueError:
                diff_days = None

        nivel = ""
        msg = ""
        prioridade = str(p["prioridade"] or "NORMAL")
        eh_hc = bool(p["eh_hc"])

        if eh_responsavel:
            if diff_days is not None and diff_days <= 2:
                nivel = "CRITICO" if diff_days <= 1 else "AVISO"
                msg = _descrever_prazo_alerta(diff_days, prazo_str)
                if eh_hc:
                    nivel = "CRITICO"
                    msg += " • Habeas Corpus (HC)"
                elif prioridade == "URGENTE":
                    nivel = "CRITICO"
                    msg += " • Processo URGENTE"
            elif eh_hc or prioridade == "URGENTE":
                nivel = "CRITICO"
                prefixo_urg = "Habeas Corpus (HC)" if eh_hc else "Processo URGENTE"
                msg = (
                    f"{prefixo_urg} aguardando tratamento ({_descrever_prazo_alerta(diff_days, prazo_str)})"
                    if diff_days is not None
                    else f"{prefixo_urg} sem prazo definido — atenção imediata"
                )
        elif eh_adm_mon:
            # ADM recebe alerta apenas quando vence hoje (== 0) ou já está atrasado (< 0), ou URGENTE parado > 24h
            if diff_days is not None and diff_days <= 0:
                nivel = "CRITICO"
                msg = _descrever_prazo_alerta(diff_days, prazo_str)
                if eh_hc:
                    msg += " • Habeas Corpus (HC)"
            elif (eh_hc or prioridade == "URGENTE") and diff_days is None and str(p["criado_em"] or "") <= limite_24h_iso:
                nivel = "CRITICO"
                msg = (
                    "Habeas Corpus (HC) aberto há mais de 24h sem prazo definido"
                    if eh_hc
                    else "Processo URGENTE aberto há mais de 24h sem prazo definido"
                )

        if not nivel:
            continue

        estado = estados.get((pid, "PROCESSO"))
        if estado and estado.get("adiado_ate"):
            adiado_dt = _parse_iso_dt(str(estado["adiado_ate"]))
            if adiado_dt is not None and adiado_dt > agora_dt:
                continue

        resumo = str(p["resumo_gabinete"] or p["assunto"] or "")
        titulo_prefix = "Atenção ao Prazo (Chefia)" if eh_adm_mon else "Alerta de Prazo"
        if eh_hc:
            titulo_prefix = f"[HC] {titulo_prefix}"
        elif prioridade == "URGENTE" and (diff_days is None or diff_days > 1):
            titulo_prefix = "Processo URGENTE"
        alertas.append(
            {
                "chave": f"PROCESSO:{pid}",
                "origem": "PROCESSO",
                "processo_id": pid,
                "despacho_id": None,
                "nup": str(p["nup"]),
                "resumo": resumo,
                "prioridade": prioridade,
                "eh_hc": eh_hc,
                "nivel": nivel,
                "titulo": f"{titulo_prefix}: {p['nup']}",
                "mensagem": msg,
                "prazo": prazo_str,
                "dias_restantes": diff_days,
                "responsavel_nome": str(p["responsavel_nome"] or "Sem responsável"),
                "setor_nome": "",
                "eh_adm_monitoramento": eh_adm_mon,
            }
        )

    # 2. Alertas de Retorno de Despachos Externos
    despachos = conn.execute(
        """
        SELECT
            d.id AS despacho_id, d.processo_id, d.setor_nome_snapshot, d.anotacao,
            d.prazo_retorno, d.despachado_por_id,
            p.nup, p.resumo_gabinete, p.assunto, p.prioridade, p.eh_hc, p.responsavel_id,
            COALESCE(r.nome_completo, ud.nome_completo, '') AS responsavel_nome
        FROM despachos_externos d
        JOIN processos p ON p.id = d.processo_id
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        LEFT JOIN usuarios ud ON ud.id = d.despachado_por_id
        WHERE d.status = 'EM_TRANSITO'
          AND p.status != 'CONCLUIDO'
          AND d.prazo_retorno IS NOT NULL
          AND d.prazo_retorno != ''
        """
    ).fetchall()

    for d in despachos:
        pid = int(d["processo_id"])
        did = int(d["despacho_id"])
        resp_efetivo = d["responsavel_id"] if d["responsavel_id"] is not None else d["despachado_por_id"]
        eh_responsavel = resp_efetivo is not None and int(resp_efetivo) == uid
        eh_adm_mon = is_admin and not eh_responsavel
        if not eh_responsavel and not eh_adm_mon:
            continue

        prazo_str = str(d["prazo_retorno"] or "").strip()
        try:
            diff_days = (date.fromisoformat(prazo_str[:10]) - hoje).days
        except ValueError:
            continue

        nivel = ""
        if eh_responsavel:
            if diff_days <= 1:
                nivel = "CRITICO"
            elif diff_days == 2:
                nivel = "AVISO"
        elif eh_adm_mon and diff_days <= 0:
            nivel = "CRITICO"

        if not nivel:
            continue

        estado = estados.get((pid, "DESPACHO"))
        if estado and estado.get("adiado_ate"):
            adiado_dt = _parse_iso_dt(str(estado["adiado_ate"]))
            if adiado_dt is not None and adiado_dt > agora_dt:
                continue

        setor_nome = str(d["setor_nome_snapshot"])
        msg = f"{_descrever_prazo_alerta(diff_days, prazo_str, f'de retorno ({setor_nome})')}"
        alertas.append(
            {
                "chave": f"DESPACHO:{pid}",
                "origem": "DESPACHO",
                "processo_id": pid,
                "despacho_id": did,
                "nup": str(d["nup"]),
                "resumo": str(d["resumo_gabinete"] or d["assunto"] or ""),
                "prioridade": str(d["prioridade"] or "NORMAL"),
                "eh_hc": bool(d["eh_hc"]),
                "nivel": nivel,
                "titulo": f"{'[HC] ' if d['eh_hc'] else ''}Retorno de Despacho: {d['nup']} ({setor_nome})",
                "mensagem": msg,
                "prazo": prazo_str,
                "dias_restantes": diff_days,
                "responsavel_nome": str(d["responsavel_nome"] or "Sem responsável"),
                "setor_nome": setor_nome,
                "eh_adm_monitoramento": eh_adm_mon,
            }
        )

    alertas.sort(
        key=lambda a: (
            0 if a.get("eh_hc") else 1,
            0 if a["nivel"] == "CRITICO" else 1,
            a["dias_restantes"] if a["dias_restantes"] is not None else 9999,
            0 if a["prioridade"] == "URGENTE" else 1,
            0 if a["origem"] == "PROCESSO" else 1,
            int(a["processo_id"]),
        )
    )
    return alertas


def registrar_soneca_alerta(
    conn: sqlite3.Connection,
    *,
    usuario: dict,
    processo_id: int,
    origem: str,
    opcao_soneca: str,
    comentario: str,
    despacho_id: int | None = None,
    agora: datetime | None = None,
) -> dict:
    origem_norm = (origem or "PROCESSO").strip().upper()
    if origem_norm not in ORIGENS_ALERTA:
        raise ValueError("Origem de alerta inválida.")

    opcao_norm = (opcao_soneca or "").strip().lower()
    if opcao_norm not in OPCOES_SONECA:
        raise ValueError("Opção de soneca inválida (use 2h, 4h ou amanha).")

    coment = (comentario or "").strip()
    if len(coment) < 5:
        raise ValueError(
            "Escreva um comentário de atualização (mín. 5 caracteres) antes de adiar o alerta."
        )

    proc = conn.execute("SELECT id, nup FROM processos WHERE id = ?", (processo_id,)).fetchone()
    if proc is None:
        raise ValueError("Processo não encontrado.")

    agora_dt = agora or agora_local()
    if agora_dt.tzinfo is None:
        agora_dt = agora_dt.replace(tzinfo=TZ_FORTALEZA)

    label, delta = OPCOES_SONECA[opcao_norm]
    if delta is not None:
        adiado_dt = agora_dt + delta
    else:
        amanha_data = agora_dt.date() + timedelta(days=1)
        adiado_dt = datetime.combine(amanha_data, time(8, 0), tzinfo=TZ_FORTALEZA)

    agora_str = agora_dt.replace(microsecond=0).isoformat()
    adiado_iso = adiado_dt.replace(microsecond=0).isoformat()
    uid = int(usuario["id"])

    conn.execute(
        """
        UPDATE processos
        SET observacao_atual = ?, atualizado_em = ?
        WHERE id = ?
        """,
        (coment, agora_str, processo_id),
    )

    prefixo = "Retorno de despacho" if origem_norm == "DESPACHO" else "Prazo"
    resumo_aud = f"[Soneca {label} — {prefixo}] {coment}"
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (?, ?, 'ATUALIZACAO_PRAZO', ?, ?, ?)
        """,
        (
            processo_id,
            uid,
            resumo_aud,
            json.dumps(
                {
                    "origem": origem_norm,
                    "opcao_soneca": opcao_norm,
                    "adiado_ate": adiado_iso,
                    "despacho_id": despacho_id,
                },
                ensure_ascii=False,
            ),
            agora_str,
        ),
    )

    conn.execute(
        """
        INSERT INTO alertas_prazo_estado (
            usuario_id, processo_id, despacho_id, origem, adiado_ate,
            ultimo_disparo_em, qtd_disparos, atualizado_em
        ) VALUES (?, ?, ?, ?, ?, ?, 0, ?)
        ON CONFLICT(usuario_id, processo_id, origem) DO UPDATE SET
            despacho_id = COALESCE(excluded.despacho_id, alertas_prazo_estado.despacho_id),
            adiado_ate = excluded.adiado_ate,
            atualizado_em = excluded.atualizado_em
        """,
        (uid, processo_id, despacho_id, origem_norm, adiado_iso, agora_str, agora_str),
    )

    conn.execute(
        """
        UPDATE notificacoes
        SET lida = 1, lida_em = ?
        WHERE usuario_id = ? AND processo_id = ? AND tipo IN ('ALERTA_PRAZO', 'ALERTA_DESPACHO') AND lida = 0
        """,
        (agora_str, uid, processo_id),
    )

    sync_processo_fts(conn, processo_id)
    conn.commit()
    return {"ok": True, "adiado_ate": adiado_iso, "opcao": opcao_norm, "label": label}


def verificar_e_disparar_alertas(
    conn: sqlite3.Connection,
    settings: Settings,
    broker: NotificationBroker | None = None,
    agora: datetime | None = None,
) -> int:
    """Verifica todos os usuários ativos e dispara notificações SSE/persistidas de prazos vencendo."""
    agora_dt = (agora or agora_local()).replace(microsecond=0)
    if agora_dt.tzinfo is None:
        agora_dt = agora_dt.replace(tzinfo=TZ_FORTALEZA)
    agora_str = agora_dt.isoformat()

    usuarios = [
        dict(r)
        for r in conn.execute(
            "SELECT id, username, nome_completo, papel, ativo, is_principal FROM usuarios WHERE ativo = 1"
        ).fetchall()
    ]

    disparos = 0
    for u in usuarios:
        uid = int(u["id"])
        alertas = avaliar_alertas_ativos_usuario(conn, u, agora=agora_dt)
        for al in alertas:
            pid = int(al["processo_id"])
            origem = str(al["origem"])
            estado = conn.execute(
                """
                SELECT ultimo_disparo_em
                FROM alertas_prazo_estado
                WHERE usuario_id = ? AND processo_id = ? AND origem = ?
                """,
                (uid, pid, origem),
            ).fetchone()

            intervalo = timedelta(hours=2 if al["nivel"] == "CRITICO" else 4)
            deve_disparar = True
            if estado and estado["ultimo_disparo_em"]:
                ult_dt = _parse_iso_dt(str(estado["ultimo_disparo_em"]))
                if ult_dt is not None and (agora_dt - ult_dt) < intervalo:
                    deve_disparar = False

            if not deve_disparar:
                continue

            conn.execute(
                """
                INSERT INTO alertas_prazo_estado (
                    usuario_id, processo_id, despacho_id, origem, adiado_ate,
                    ultimo_disparo_em, qtd_disparos, atualizado_em
                ) VALUES (?, ?, ?, ?, NULL, ?, 1, ?)
                ON CONFLICT(usuario_id, processo_id, origem) DO UPDATE SET
                    despacho_id = COALESCE(excluded.despacho_id, alertas_prazo_estado.despacho_id),
                    ultimo_disparo_em = excluded.ultimo_disparo_em,
                    qtd_disparos = alertas_prazo_estado.qtd_disparos + 1,
                    atualizado_em = excluded.atualizado_em
                """,
                (uid, pid, al.get("despacho_id"), origem, agora_str, agora_str),
            )

            criar_notificacao(
                conn,
                settings,
                usuario_id=uid,
                processo_id=pid,
                tipo="ALERTA_DESPACHO" if origem == "DESPACHO" else "ALERTA_PRAZO",
                titulo=al["titulo"],
                mensagem=f"{al['mensagem']} — {al['resumo']}",
                broker=broker,
                enviar_email=(al["nivel"] == "CRITICO"),
                prioridade=str(al["prioridade"]),
                nivel=str(al["nivel"]),
                requer_acao=True,
                evento="alerta_prazo",
            )
            disparos += 1

    limpas = limpar_notificacoes_lidas_antigas(
        conn,
        hoje=agora_dt.date().isoformat(),
        commit=False,
    )
    if disparos > 0 or limpas > 0:
        conn.commit()
    return disparos


def limpar_alertas_processo_concluido(conn: sqlite3.Connection, processo_id: int) -> None:
    conn.execute("DELETE FROM alertas_prazo_estado WHERE processo_id = ?", (processo_id,))
