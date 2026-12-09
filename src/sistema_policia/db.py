from __future__ import annotations

import re
import sqlite3
import tarfile
import tempfile
from datetime import datetime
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
    papel TEXT NOT NULL CHECK (papel IN ('ADMIN', 'TRIADOR', 'ANALISTA')),
    disponibilidade TEXT NOT NULL DEFAULT 'ATIVO' CHECK (disponibilidade IN ('ATIVO', 'FERIAS', 'AFASTADO')),
    ativo INTEGER NOT NULL DEFAULT 1,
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
    lida INTEGER NOT NULL DEFAULT 0,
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

CREATE INDEX IF NOT EXISTS idx_sessoes_expira ON sessoes(expira_em);
CREATE INDEX IF NOT EXISTS idx_processos_status ON processos(status);
CREATE INDEX IF NOT EXISTS idx_processos_responsavel ON processos(responsavel_id, status);
CREATE INDEX IF NOT EXISTS idx_processos_prioridade_prazo ON processos(prioridade, prazo);
CREATE INDEX IF NOT EXISTS idx_processos_nup_digitos ON processos(nup_digitos);
CREATE INDEX IF NOT EXISTS idx_auditoria_processo ON auditoria(processo_id, criado_em DESC);
CREATE INDEX IF NOT EXISTS idx_notificacoes_usuario ON notificacoes(usuario_id, lida, criado_em DESC);
CREATE INDEX IF NOT EXISTS idx_proc_etiquetas_etiqueta ON processo_etiquetas(etiqueta_id);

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


def init_db(conn: sqlite3.Connection) -> None:
    """Cria tabelas, aplica migrações não-destrutivas, garante etiquetas padrão e FTS5."""
    conn.executescript(SCHEMA_SQL)

    cols_proc = _colunas_tabela(conn, "processos")
    if "resumo_gabinete" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN resumo_gabinete TEXT NOT NULL DEFAULT ''")
    if "etiqueta_outros_texto" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN etiqueta_outros_texto TEXT NOT NULL DEFAULT ''")
    if "trecho_sugerido" not in cols_proc:
        conn.execute("ALTER TABLE processos ADD COLUMN trecho_sugerido TEXT NOT NULL DEFAULT ''")

    _garantir_etiquetas_padrao(conn)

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
               assunto, categoria_interna, interessado, orgao_origem,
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
        WHERE processo_id = ? AND acao IN ('OBSERVACAO', 'DISTRIBUICAO', 'REATRIBUICAO', 'STATUS', 'UPLOAD_PROCESSO', 'RETORNO_NUP')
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
            row["orgao_origem"],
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

    return destino
