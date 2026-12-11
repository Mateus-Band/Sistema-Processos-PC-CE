from __future__ import annotations

import re
import sqlite3
import tarfile
import tempfile
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sistema_policia.config import Settings

TZ_FORTALEZA = ZoneInfo("America/Fortaleza")


def agora_local() -> datetime:
    """Retorna a data e hora atual no fuso de Fortaleza."""
    return datetime.now(TZ_FORTALEZA).replace(microsecond=0)


def agora_iso() -> str:
    """Retorna timestamp ISO 8601 no fuso de Fortaleza."""
    return agora_local().isoformat()


def hoje_iso() -> str:
    """Retorna a data local no formato YYYY-MM-DD."""
    return agora_local().date().isoformat()


def parse_data_entrada(valor: str | None) -> str | None:
    """Aceita data em dd/mm/aaaa ou YYYY-MM-DD e normaliza para ISO YYYY-MM-DD."""
    if valor is None:
        return None
    val = valor.strip()
    if not val:
        return None
    if len(val) == 10 and val[2] == "/" and val[5] == "/":
        dd, mm, yyyy = val.split("/")
        if dd.isdigit() and mm.isdigit() and yyyy.isdigit():
            return date(int(yyyy), int(mm), int(dd)).isoformat()
        raise ValueError("Data inválida. Use o formato dd/mm/aaaa.")
    if len(val) == 10 and val[4] == "-" and val[7] == "-":
        try:
            return date.fromisoformat(val).isoformat()
        except ValueError as exc:
            raise ValueError("Data inválida. Use o formato dd/mm/aaaa.") from exc
    raise ValueError("Data inválida. Use o formato dd/mm/aaaa.")


def connect_db(db_path: Path) -> sqlite3.Connection:
    """Abre conexão SQLite configurada para concorrência segura em WAL."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    nome_completo TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    senha_hash TEXT NOT NULL,
    papel TEXT NOT NULL CHECK (papel IN ('ADMIN', 'CATALOGADOR', 'ANALISTA')),
    disponibilidade TEXT NOT NULL DEFAULT 'ATIVO' CHECK (disponibilidade IN ('ATIVO', 'FERIAS', 'AFASTADO')),
    ativo INTEGER NOT NULL DEFAULT 1,
    is_principal INTEGER NOT NULL DEFAULT 0,
    precisa_trocar_senha INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessoes (
    token_hash TEXT PRIMARY KEY,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    expira_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nup TEXT NOT NULL UNIQUE,
    nup_digitos TEXT NOT NULL DEFAULT '',
    assunto TEXT NOT NULL DEFAULT '',
    resumo_gabinete TEXT NOT NULL DEFAULT '',
    etiqueta_outros_texto TEXT NOT NULL DEFAULT '',
    trecho_sugerido TEXT NOT NULL DEFAULT '',
    categoria_interna TEXT NOT NULL DEFAULT '',
    interessado TEXT NOT NULL DEFAULT '',
    orgao_origem TEXT NOT NULL DEFAULT '',
    unidade_atual TEXT NOT NULL DEFAULT '',
    nivel_acesso TEXT NOT NULL DEFAULT 'Normal',
    prioridade TEXT NOT NULL DEFAULT 'NORMAL' CHECK (prioridade IN ('NORMAL', 'ALTA', 'URGENTE')),
    eh_hc INTEGER NOT NULL DEFAULT 0,
    origem_tipo TEXT NOT NULL DEFAULT '' CHECK (origem_tipo IN ('', 'INTERNA', 'EXTERNA')),
    origem_setor_id INTEGER REFERENCES setores_destino(id) ON DELETE SET NULL,
    origem_setor_nome TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'AGUARDANDO_DISTRIBUICAO' CHECK (
        status IN ('AGUARDANDO_DISTRIBUICAO', 'NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO', 'CONCLUIDO')
    ),
    prazo TEXT,
    responsavel_id INTEGER REFERENCES usuarios(id),
    ultimo_responsavel_id INTEGER REFERENCES usuarios(id),
    criado_por_id INTEGER NOT NULL REFERENCES usuarios(id),
    qtd_entradas INTEGER NOT NULL DEFAULT 1,
    foi_retorno INTEGER NOT NULL DEFAULT 0,
    data_abertura_suite TEXT NOT NULL DEFAULT '',
    texto_extraido TEXT NOT NULL DEFAULT '',
    usou_ocr INTEGER NOT NULL DEFAULT 0,
    observacao_atual TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    distribuido_em TEXT,
    concluido_em TEXT
);

CREATE TABLE IF NOT EXISTS processo_arquivos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    processo_id INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    versao INTEGER NOT NULL,
    nome_original TEXT NOT NULL,
    caminho_relativo TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    tamanho_bytes INTEGER NOT NULL,
    num_paginas INTEGER NOT NULL DEFAULT 1,
    usou_ocr INTEGER NOT NULL DEFAULT 0,
    enviado_por_id INTEGER NOT NULL REFERENCES usuarios(id),
    criado_em TEXT NOT NULL,
    UNIQUE(processo_id, versao)
);

CREATE TABLE IF NOT EXISTS auditoria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    processo_id INTEGER REFERENCES processos(id) ON DELETE CASCADE,
    usuario_id INTEGER REFERENCES usuarios(id),
    acao TEXT NOT NULL,
    resumo TEXT NOT NULL,
    detalhes_json TEXT NOT NULL DEFAULT '{}',
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notificacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    processo_id INTEGER REFERENCES processos(id) ON DELETE CASCADE,
    tipo TEXT NOT NULL,
    titulo TEXT NOT NULL,
    mensagem TEXT NOT NULL,
    nivel TEXT NOT NULL DEFAULT 'INFO',
    requer_acao INTEGER NOT NULL DEFAULT 0,
    lida INTEGER NOT NULL DEFAULT 0,
    lida_em TEXT,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS etiquetas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    cor TEXT NOT NULL DEFAULT '#1d4ed8',
    sistema INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    ordem INTEGER NOT NULL DEFAULT 100,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processo_etiquetas (
    processo_id INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    etiqueta_id INTEGER NOT NULL REFERENCES etiquetas(id) ON DELETE CASCADE,
    PRIMARY KEY (processo_id, etiqueta_id)
);

CREATE TABLE IF NOT EXISTS atualizacoes_pendentes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    processo_id INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    nome_original TEXT NOT NULL,
    caminho_temp TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    tamanho_bytes INTEGER NOT NULL,
    num_paginas INTEGER NOT NULL DEFAULT 1,
    usou_ocr INTEGER NOT NULL DEFAULT 0,
    dados_extraidos_json TEXT NOT NULL DEFAULT '{}',
    dados_manuais_json TEXT NOT NULL DEFAULT '{}',
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processo_relacionados (
    processo_id_a INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    processo_id_b INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    criado_por_id INTEGER REFERENCES usuarios(id),
    criado_em TEXT NOT NULL,
    PRIMARY KEY (processo_id_a, processo_id_b),
    CHECK (processo_id_a < processo_id_b)
);

CREATE TABLE IF NOT EXISTS setores_destino (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    sigla TEXT NOT NULL DEFAULT '',
    ativo INTEGER NOT NULL DEFAULT 1,
    ordem INTEGER NOT NULL DEFAULT 100,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS despachos_externos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    processo_id INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    setor_id INTEGER REFERENCES setores_destino(id) ON DELETE SET NULL,
    setor_nome_snapshot TEXT NOT NULL,
    anotacao TEXT NOT NULL,
    prazo_retorno TEXT,
    status TEXT NOT NULL DEFAULT 'EM_TRANSITO' CHECK (status IN ('EM_TRANSITO', 'RETORNADO')),
    despachado_por_id INTEGER NOT NULL REFERENCES usuarios(id),
    despachado_em TEXT NOT NULL,
    retornado_por_id INTEGER REFERENCES usuarios(id),
    retornado_em TEXT,
    observacao_retorno TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS alertas_prazo_estado (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    processo_id INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    despacho_id INTEGER REFERENCES despachos_externos(id) ON DELETE SET NULL,
    origem TEXT NOT NULL CHECK (origem IN ('PROCESSO', 'DESPACHO')),
    adiado_ate TEXT,
    ultimo_disparo_em TEXT,
    qtd_disparos INTEGER NOT NULL DEFAULT 0,
    atualizado_em TEXT NOT NULL,
    UNIQUE(usuario_id, processo_id, origem)
);

CREATE TABLE IF NOT EXISTS processo_responsaveis_historico (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    processo_id INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
    responsavel_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    responsavel_nome TEXT NOT NULL,
    atribuido_por_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    atribuido_por_nome TEXT NOT NULL DEFAULT '',
    motivo TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_proc_resp_hist_proc ON processo_responsaveis_historico(processo_id, id ASC);

CREATE INDEX IF NOT EXISTS idx_sessoes_expira ON sessoes(expira_em);
CREATE INDEX IF NOT EXISTS idx_processos_status ON processos(status);
CREATE INDEX IF NOT EXISTS idx_processos_responsavel ON processos(responsavel_id, status);
CREATE INDEX IF NOT EXISTS idx_processos_prioridade_prazo ON processos(prioridade, prazo);
CREATE INDEX IF NOT EXISTS idx_processos_nup_digitos ON processos(nup_digitos);
CREATE INDEX IF NOT EXISTS idx_auditoria_processo ON auditoria(processo_id, criado_em DESC);
CREATE INDEX IF NOT EXISTS idx_notificacoes_usuario ON notificacoes(usuario_id, lida, criado_em DESC);
CREATE INDEX IF NOT EXISTS idx_proc_etiquetas_etiqueta ON processo_etiquetas(etiqueta_id);
CREATE INDEX IF NOT EXISTS idx_proc_relacionados_b ON processo_relacionados(processo_id_b);
CREATE INDEX IF NOT EXISTS idx_despachos_status_prazo ON despachos_externos(status, prazo_retorno);
CREATE INDEX IF NOT EXISTS idx_despachos_processo ON despachos_externos(processo_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_alertas_usuario_adiado ON alertas_prazo_estado(usuario_id, adiado_ate);

CREATE VIRTUAL TABLE IF NOT EXISTS processos_fts USING fts5(
    nup,
    nup_digitos,
    resumo_gabinete,
    etiquetas,
    interessado,
    assunto,
    categoria_interna,
    orgao_origem,
    observacoes,
    texto_extraido,
    tokenize='unicode61 remove_diacritics 2'
);
"""

ETIQUETAS_PADRAO: tuple[tuple[str, str, int, int], ...] = (
    ("Judicial / MP", "#b91c1c", 0, 10),
    ("Pessoal / Remoção", "#1d4ed8", 0, 20),
    ("Readaptação / Saúde", "#7c3aed", 0, 30),
    ("Férias / Licença", "#0f766e", 0, 40),
    ("Contrato / Licitação", "#b45309", 0, 50),
    ("Corregedoria / PAD", "#991b1b", 0, 60),
    ("Ofício Externo", "#334155", 0, 70),
    ("Outros", "#475569", 1, 999),
)

SETORES_PADRAO: tuple[tuple[str, str, int], ...] = (
    ("Setor 1", "SETOR-1", 10),
    ("Setor 2", "SETOR-2", 20),
)


def _colunas_tabela(conn: sqlite3.Connection, tabela: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({tabela})").fetchall()}


def _garantir_etiquetas_padrao(conn: sqlite3.Connection) -> None:
    agora = agora_iso()
    total = int(conn.execute("SELECT COUNT(*) FROM etiquetas").fetchone()[0])
    if total == 0:
        for nome, cor, sistema, ordem in ETIQUETAS_PADRAO:
            conn.execute(
                """
                INSERT INTO etiquetas (nome, cor, sistema, ativo, ordem, criado_em)
                VALUES (?, ?, ?, 1, ?, ?)
                """,
                (nome, cor, sistema, ordem, agora),
            )
    else:
        outros = conn.execute("SELECT id FROM etiquetas WHERE lower(nome) = 'outros'").fetchone()
        if outros is None:
            conn.execute(
                """
                INSERT INTO etiquetas (nome, cor, sistema, ativo, ordem, criado_em)
                VALUES ('Outros', '#475569', 1, 1, 999, ?)
                """,
                (agora,),
            )
        else:
            conn.execute("UPDATE etiquetas SET sistema = 1, ativo = 1 WHERE id = ?", (outros["id"],))


def _garantir_setores_padrao(conn: sqlite3.Connection) -> None:
    agora = agora_iso()
    total = int(conn.execute("SELECT COUNT(*) FROM setores_destino").fetchone()[0])
    if total == 0:
        ja_gerenciou = int(
            conn.execute(
                "SELECT COUNT(*) FROM auditoria WHERE acao IN ('CRIAR_SETOR', 'EXCLUIR_SETOR')"
            ).fetchone()[0]
        )
        if ja_gerenciou > 0:
            return
        for nome, sigla, ordem in SETORES_PADRAO:
            conn.execute(
                """
                INSERT INTO setores_destino (nome, sigla, ativo, ordem, criado_em)
                VALUES (?, ?, 1, ?, ?)
                """,
                (nome, sigla, ordem, agora),
            )


def _migrar_despachos_externos(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'despachos_externos'"
    ).fetchone()
    if row is None:
        return
    ddl_upper = str(row["sql"] or "").upper()
    if "ON DELETE SET NULL" in ddl_upper and "SETOR_ID INTEGER NOT NULL" not in ddl_upper:
        return

    if conn.in_transaction:
        conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF;")
    try:
        conn.execute("BEGIN;")
        conn.execute("DROP TABLE IF EXISTS despachos_externos_nova;")
        conn.execute(
            """
            CREATE TABLE despachos_externos_nova (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                processo_id INTEGER NOT NULL REFERENCES processos(id) ON DELETE CASCADE,
                setor_id INTEGER REFERENCES setores_destino(id) ON DELETE SET NULL,
                setor_nome_snapshot TEXT NOT NULL,
                anotacao TEXT NOT NULL,
                prazo_retorno TEXT,
                status TEXT NOT NULL DEFAULT 'EM_TRANSITO' CHECK (status IN ('EM_TRANSITO', 'RETORNADO')),
                despachado_por_id INTEGER NOT NULL REFERENCES usuarios(id),
                despachado_em TEXT NOT NULL,
                retornado_por_id INTEGER REFERENCES usuarios(id),
                retornado_em TEXT,
                observacao_retorno TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.execute(
            """
            INSERT INTO despachos_externos_nova (
                id, processo_id, setor_id, setor_nome_snapshot, anotacao, prazo_retorno,
                status, despachado_por_id, despachado_em, retornado_por_id, retornado_em, observacao_retorno
            )
            SELECT
                id, processo_id, setor_id, setor_nome_snapshot, anotacao, prazo_retorno,
                status, despachado_por_id, despachado_em, retornado_por_id, retornado_em, observacao_retorno
            FROM despachos_externos;
            """
        )
        conn.execute("DROP TABLE despachos_externos;")
        conn.execute("ALTER TABLE despachos_externos_nova RENAME TO despachos_externos;")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_despachos_status_prazo ON despachos_externos(status, prazo_retorno);"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_despachos_processo ON despachos_externos(processo_id, id DESC);"
        )
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON;")


def _migrar_usuarios(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'usuarios'"
    ).fetchone()
    if row is None:
        return
    ddl = str(row["sql"] or "")
    precisa_recriar = ("'TRIADOR'" in ddl) or ("'CATALOGADOR'" not in ddl)
    cols = _colunas_tabela(conn, "usuarios")

    if precisa_recriar:
        if conn.in_transaction:
            conn.commit()
        conn.execute("PRAGMA foreign_keys=OFF;")
        try:
            sel_principal = "is_principal" if "is_principal" in cols else "0"
            sel_troca = "precisa_trocar_senha" if "precisa_trocar_senha" in cols else "0"
            conn.execute("BEGIN;")
            conn.execute("DROP TABLE IF EXISTS usuarios_new;")
            conn.execute(
                """
                CREATE TABLE usuarios_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    nome_completo TEXT NOT NULL,
                    email TEXT NOT NULL DEFAULT '',
                    senha_hash TEXT NOT NULL,
                    papel TEXT NOT NULL CHECK (papel IN ('ADMIN', 'CATALOGADOR', 'ANALISTA')),
                    disponibilidade TEXT NOT NULL DEFAULT 'ATIVO' CHECK (disponibilidade IN ('ATIVO', 'FERIAS', 'AFASTADO')),
                    ativo INTEGER NOT NULL DEFAULT 1,
                    is_principal INTEGER NOT NULL DEFAULT 0,
                    precisa_trocar_senha INTEGER NOT NULL DEFAULT 0,
                    criado_em TEXT NOT NULL
                );
                """
            )
            conn.execute(
                f"""
                INSERT INTO usuarios_new (
                    id, username, nome_completo, email, senha_hash,
                    papel, disponibilidade, ativo, is_principal, precisa_trocar_senha, criado_em
                )
                SELECT
                    id, username, nome_completo, email, senha_hash,
                    CASE WHEN papel = 'TRIADOR' THEN 'CATALOGADOR' ELSE papel END,
                    disponibilidade, ativo, {sel_principal}, {sel_troca}, criado_em
                FROM usuarios;
                """
            )
            conn.execute("DROP TABLE usuarios;")
            conn.execute("ALTER TABLE usuarios_new RENAME TO usuarios;")
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON;")
    else:
        if "is_principal" not in cols:
            conn.execute("ALTER TABLE usuarios ADD COLUMN is_principal INTEGER NOT NULL DEFAULT 0")
        if "precisa_trocar_senha" not in cols:
            conn.execute("ALTER TABLE usuarios ADD COLUMN precisa_trocar_senha INTEGER NOT NULL DEFAULT 0")

    tem_principal = int(conn.execute("SELECT COUNT(*) FROM usuarios WHERE is_principal = 1").fetchone()[0])
    if tem_principal == 0:
        adm = conn.execute(
            "SELECT id FROM usuarios WHERE papel = 'ADMIN' AND lower(username) = 'chefe' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if adm is None:
            adm = conn.execute(
                "SELECT id FROM usuarios WHERE papel = 'ADMIN' ORDER BY id ASC LIMIT 1"
            ).fetchone()
        if adm is not None:
            conn.execute("UPDATE usuarios SET is_principal = 1 WHERE id = ?", (int(adm["id"]),))


def init_db(conn: sqlite3.Connection) -> None:
    """Cria tabelas, aplica migrações não-destrutivas, garante etiquetas/setores padrão e FTS5."""
    conn.executescript(SCHEMA_SQL)
    _migrar_usuarios(conn)
    _migrar_despachos_externos(conn)

    cols_proc = _colunas_tabela(conn, "processos")
    if "resumo_gabinete" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN resumo_gabinete TEXT NOT NULL DEFAULT ''")
    if "etiqueta_outros_texto" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN etiqueta_outros_texto TEXT NOT NULL DEFAULT ''")
    if "trecho_sugerido" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN trecho_sugerido TEXT NOT NULL DEFAULT ''")
    if "eh_hc" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN eh_hc INTEGER NOT NULL DEFAULT 0")
    if "origem_tipo" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN origem_tipo TEXT NOT NULL DEFAULT ''")
    if "origem_setor_id" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN origem_setor_id INTEGER")
    if "origem_setor_nome" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN origem_setor_nome TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_processos_hc ON processos(eh_hc DESC, prioridade, prazo)")

    cols_notif = _colunas_tabela(conn, "notificacoes")
    if "nivel" not in cols_notif:
        conn.execute("ALTER TABLE notificacoes ADD COLUMN nivel TEXT NOT NULL DEFAULT 'INFO'")
    if "requer_acao" not in cols_notif:
        conn.execute("ALTER TABLE notificacoes ADD COLUMN requer_acao INTEGER NOT NULL DEFAULT 0")
    if "lida_em" not in cols_notif:
        conn.execute("ALTER TABLE notificacoes ADD COLUMN lida_em TEXT")

    _garantir_etiquetas_padrao(conn)
    _garantir_setores_padrao(conn)

    sem_hist = conn.execute(
        """
        SELECT p.id, p.responsavel_id, u.nome_completo, p.criado_por_id,
               COALESCE(uc.nome_completo, '') AS criado_por_nome,
               COALESCE(p.distribuido_em, p.atualizado_em, p.criado_em) AS dt_reg
        FROM processos p
        JOIN usuarios u ON u.id = p.responsavel_id
        LEFT JOIN usuarios uc ON uc.id = p.criado_por_id
        WHERE p.responsavel_id IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM processo_responsaveis_historico h WHERE h.processo_id = p.id
          )
        """
    ).fetchall()
    for r in sem_hist:
        conn.execute(
            """
            INSERT INTO processo_responsaveis_historico (
                processo_id, responsavel_id, responsavel_nome,
                atribuido_por_id, atribuido_por_nome, motivo, criado_em
            ) VALUES (?, ?, ?, ?, ?, 'Atribuição registrada', ?)
            """,
            (
                int(r["id"]),
                int(r["responsavel_id"]),
                str(r["nome_completo"]),
                int(r["criado_por_id"]) if r["criado_por_id"] is not None else None,
                str(r["criado_por_nome"] or ""),
                str(r["dt_reg"] or agora_iso()),
            ),
        )

    cols_fts = _colunas_tabela(conn, "processos_fts")
    if "resumo_gabinete" not in cols_fts or "etiquetas" not in cols_fts:
        conn.execute("DROP TABLE IF EXISTS processos_fts")
        conn.execute(
            """
            CREATE VIRTUAL TABLE processos_fts USING fts5(
                nup,
                nup_digitos,
                resumo_gabinete,
                etiquetas,
                interessado,
                assunto,
                categoria_interna,
                orgao_origem,
                observacoes,
                texto_extraido,
                tokenize='unicode61 remove_diacritics 2'
            )
            """
        )
        for row_id in conn.execute("SELECT id FROM processos").fetchall():
            sync_processo_fts(conn, int(row_id["id"]))

    conn.commit()


def sanitize_fts_query(query: str) -> str:
    """Converte uma consulta livre (incluindo NUP com pontos/barras/traços) para FTS5 seguro."""
    tokens = re.findall(r"\w+", query.strip(), flags=re.UNICODE)
    if not tokens:
        return ""
    return " ".join(f'"{token}"*' for token in tokens[:12])


def sync_processo_fts(conn: sqlite3.Connection, processo_id: int) -> None:
    """Atualiza o índice FTS5 de um processo agregando resumo, etiquetas e observações."""
    row = conn.execute(
        """
        SELECT id, nup, nup_digitos, resumo_gabinete, etiqueta_outros_texto,
               assunto, categoria_interna, interessado, orgao_origem, origem_setor_nome,
               observacao_atual, texto_extraido
        FROM processos WHERE id = ?
        """,
        (processo_id,),
    ).fetchone()
    conn.execute("DELETE FROM processos_fts WHERE rowid = ?", (processo_id,))
    if row is None:
        return

    etiq_rows = conn.execute(
        """
        SELECT e.nome
        FROM processo_etiquetas pe
        JOIN etiquetas e ON e.id = pe.etiqueta_id
        WHERE pe.processo_id = ?
        ORDER BY e.sistema ASC, e.ordem ASC, e.nome ASC
        """,
        (processo_id,),
    ).fetchall()
    etiquetas_txt = " | ".join(
        parte for parte in [*(r["nome"] for r in etiq_rows), row["etiqueta_outros_texto"]] if parte
    )

    obs_rows = conn.execute(
        """
        SELECT resumo FROM auditoria
        WHERE processo_id = ? AND acao IN (
            'OBSERVACAO', 'DISTRIBUICAO', 'REATRIBUICAO', 'STATUS',
            'UPLOAD_PROCESSO', 'RETORNO_NUP', 'DESPACHO_EXTERNO',
            'RETORNO_DESPACHO', 'RETORNO_DESPACHO_PDF', 'ATUALIZACAO_PRAZO'
        )
        ORDER BY id DESC LIMIT 100
        """,
        (processo_id,),
    ).fetchall()
    observacoes = " | ".join(
        parte for parte in [row["observacao_atual"], *(r["resumo"] for r in obs_rows)] if parte
    )

    conn.execute(
        """
        INSERT INTO processos_fts (
            rowid, nup, nup_digitos, resumo_gabinete, etiquetas,
            interessado, assunto, categoria_interna, orgao_origem,
            observacoes, texto_extraido
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["id"],
            row["nup"],
            row["nup_digitos"],
            row["resumo_gabinete"],
            etiquetas_txt,
            row["interessado"],
            row["assunto"],
            row["categoria_interna"],
            " | ".join(p for p in (row["origem_setor_nome"], row["orgao_origem"]) if p),
            observacoes,
            row["texto_extraido"],
        ),
    )


def criar_backup_seguro(settings: Settings) -> Path:
    """Gera backup consistente do SQLite (via API backup online) + PDFs em tar.gz."""
    settings.ensure_dirs()
    if not settings.db_path.exists():
        conn_init = connect_db(settings.db_path)
        try:
            init_db(conn_init)
        finally:
            conn_init.close()

    timestamp = agora_local().strftime("%Y%m%d_%H%M%S")
    destino = settings.backups_dir / f"backup_{timestamp}.tar.gz"
    contador = 1
    while destino.exists():
        destino = settings.backups_dir / f"backup_{timestamp}_{contador}.tar.gz"
        contador += 1

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_db = Path(tmp_dir) / "sistema.db"
        src_conn = connect_db(settings.db_path)
        dst_conn = sqlite3.connect(str(tmp_db))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        with tarfile.open(destino, "w:gz") as tar:
            tar.add(tmp_db, arcname="sistema.db")
            if settings.pdfs_dir.exists():
                tar.add(settings.pdfs_dir, arcname="pdfs")
            if settings.concluidos_dir.exists():
                tar.add(settings.concluidos_dir, arcname="concluidos")

    return destino
