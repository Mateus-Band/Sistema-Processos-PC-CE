from __future__ import annotations

from pathlib import Path

import pytest

from sistema_policia.db import connect_db, init_db, sanitize_fts_query, sync_processo_fts
from sistema_policia.security import hash_password
from sistema_policia.services.etiquetas import (
    alternar_ativo_etiqueta,
    atualizar_etiqueta,
    criar_etiqueta,
    definir_etiquetas_processo,
    listar_etiquetas,
)

SCHEMA_ANTIGO_V1 = """
CREATE TABLE usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    nome_completo TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    senha_hash TEXT NOT NULL,
    papel TEXT NOT NULL CHECK (papel IN ('ADMIN', 'TRIADOR', 'ANALISTA')),
    disponibilidade TEXT NOT NULL DEFAULT 'ATIVO',
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL
);

CREATE TABLE sessoes (
    token_hash TEXT PRIMARY KEY,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    expira_em TEXT NOT NULL
);

CREATE TABLE processos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nup TEXT NOT NULL UNIQUE,
    nup_digitos TEXT NOT NULL DEFAULT '',
    assunto TEXT NOT NULL DEFAULT '',
    categoria_interna TEXT NOT NULL DEFAULT '',
    interessado TEXT NOT NULL DEFAULT '',
    orgao_origem TEXT NOT NULL DEFAULT '',
    unidade_atual TEXT NOT NULL DEFAULT '',
    nivel_acesso TEXT NOT NULL DEFAULT 'Normal',
    prioridade TEXT NOT NULL DEFAULT 'NORMAL',
    status TEXT NOT NULL DEFAULT 'AGUARDANDO_DISTRIBUICAO',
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

CREATE TABLE processo_arquivos (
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
    criado_em TEXT NOT NULL
);

CREATE TABLE auditoria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    processo_id INTEGER REFERENCES processos(id) ON DELETE CASCADE,
    usuario_id INTEGER REFERENCES usuarios(id),
    acao TEXT NOT NULL,
    resumo TEXT NOT NULL,
    detalhes_json TEXT NOT NULL DEFAULT '{}',
    criado_em TEXT NOT NULL
);

CREATE TABLE notificacoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE CASCADE,
    processo_id INTEGER REFERENCES processos(id) ON DELETE CASCADE,
    tipo TEXT NOT NULL,
    titulo TEXT NOT NULL,
    mensagem TEXT NOT NULL,
    lida INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL
);

CREATE VIRTUAL TABLE processos_fts USING fts5(
    nup,
    nup_digitos,
    assunto,
    categoria_interna,
    interessado,
    orgao_origem,
    observacoes,
    texto_extraido,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def test_migracao_nao_destrutiva_e_crud_etiquetas(tmp_path: Path):
    db_path = tmp_path / "legado.db"
    conn = connect_db(db_path)
    conn.executescript(SCHEMA_ANTIGO_V1)
    conn.execute(
        """
        INSERT INTO usuarios (username, nome_completo, senha_hash, papel, criado_em)
        VALUES ('chefe', 'Chefe Legado', ?, 'ADMIN', '2026-12-01T10:00:00-03:00')
        """,
        (hash_password("segredo123"),),
    )
    conn.execute(
        """
        INSERT INTO usuarios (username, nome_completo, senha_hash, papel, criado_em)
        VALUES ('maria', 'Maria Triagem Legado', ?, 'TRIADOR', '2026-12-01T10:01:00-03:00')
        """,
        (hash_password("segredo123"),),
    )
    conn.execute(
        """
        INSERT INTO processos (
            nup, nup_digitos, assunto, interessado, criado_por_id,
            texto_extraido, criado_em, atualizado_em
        ) VALUES (
            '10051.000123/2026-01', '10051000123202601', 'PESSOAL - TESTE LEGADO',
            'INTERESSADO ANTIGO', 1, 'Texto antigo preservado na migracao',
            '2026-12-01T10:05:00-03:00', '2026-12-01T10:05:00-03:00'
        )
        """
    )
    conn.commit()

    # Roda init_db sobre banco v1 existente
    init_db(conn)

    # Migração de usuários: TRIADOR -> CATALOGADOR, is_principal no chefe e novo CHECK
    chefe_row = conn.execute("SELECT papel, is_principal FROM usuarios WHERE username = 'chefe'").fetchone()
    maria_row = conn.execute("SELECT papel, is_principal FROM usuarios WHERE username = 'maria'").fetchone()
    assert chefe_row["papel"] == "ADMIN" and chefe_row["is_principal"] == 1
    assert maria_row["papel"] == "CATALOGADOR" and maria_row["is_principal"] == 0

    # Setores iniciais temporários (Setor 1, Setor 2) populados automaticamente
    setores = conn.execute("SELECT nome FROM setores_destino ORDER BY ordem ASC").fetchall()
    assert [s["nome"] for s in setores] == ["Setor 1", "Setor 2"]

    cols_proc = {r[1] for r in conn.execute("PRAGMA table_info(processos)").fetchall()}
    assert {"resumo_gabinete", "etiqueta_outros_texto", "trecho_sugerido"}.issubset(cols_proc)

    cols_fts = {r[1] for r in conn.execute("PRAGMA table_info(processos_fts)").fetchall()}
    assert {"resumo_gabinete", "etiquetas"}.issubset(cols_fts)

    # Processo antigo preservado e indexado no novo FTS5
    achado = conn.execute(
        "SELECT rowid FROM processos_fts WHERE processos_fts MATCH ?",
        (sanitize_fts_query("legado preservado"),),
    ).fetchall()
    assert len(achado) == 1

    # Etiquetas padrão populadas + 'Outros' protegida
    etiquetas = listar_etiquetas(conn)
    nomes = [e["nome"] for e in etiquetas]
    assert "Judicial / MP" in nomes
    assert nomes[-1] == "Outros"
    outros = next(e for e in etiquetas if e["nome"] == "Outros")
    assert outros["sistema"] == 1

    with pytest.raises(ValueError, match="não pode ser renomeada"):
        atualizar_etiqueta(conn, int(outros["id"]), nome="Outro Nome", cor="#000000")
    with pytest.raises(ValueError, match="não pode ser desativada"):
        alternar_ativo_etiqueta(conn, int(outros["id"]), False)

    # CRUD etiqueta personalizada + reindexação FTS ao renomear
    et_id = criar_etiqueta(conn, nome="Precatório", cor="#0f766e", ordem=15, ator_id=1)
    definir_etiquetas_processo(conn, 1, [et_id, int(outros["id"])], "Caso especial MP")
    sync_processo_fts(conn, 1)
    conn.commit()

    assert len(
        conn.execute(
            "SELECT rowid FROM processos_fts WHERE processos_fts MATCH ?",
            (sanitize_fts_query("precatorio"),),
        ).fetchall()
    ) == 1

    atualizar_etiqueta(conn, et_id, nome="RPV / Precatório", cor="#1d4ed8", ordem=15, ator_id=1)
    assert len(
        conn.execute(
            "SELECT rowid FROM processos_fts WHERE processos_fts MATCH ?",
            (sanitize_fts_query("rpv"),),
        ).fetchall()
    ) == 1

    alternar_ativo_etiqueta(conn, et_id, False, ator_id=1)
    ativas = listar_etiquetas(conn, apenas_ativas=True)
    assert all(e["id"] != et_id for e in ativas)

    conn.close()
