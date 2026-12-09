# Planejamento Final — Sistema Interno de Catalogação e Distribuição de Processos (Suite / PCCE-GABDG)

> Documento técnico e operacional consolidado antes da implementação da v1.  
> **Ambiente-alvo:** Container Docker local na máquina/servidor interno do Gabinete do Delegado-Geral da Polícia Civil do Estado do Ceará (PCCE/GABDG), operando **100% na rede local (LAN)**.

---

## 1. Contexto Operacional e Problema

O Gabinete da Chefia da Polícia Civil do Ceará recebe em média **~100 processos administrativos por dia** (~2.200/mês) tramitados pelo **Suite** (`suite.ce.gov.br`, Sistema Único Integrado de Tramitação Eletrônica do Poder Executivo Estadual).

### Realidade do Gabinete
- **Equipe:** 1 Chefe de Gabinete (`ADMIN`), 1 funcionária dedicada à entrada/triagem e distribuição (`TRIADOR`) e cerca de **18 analistas generalistas** (`ANALISTA`).
- **Dor principal:** alto volume diário com controle fragmentado e dependente da memória da chefia para saber onde está cada NUP, com quem está, qual o prazo e quais são urgentes.
- **Restrições e premissas:**
  1. **Não há integração automática com o Suite:** a entrada do PDF inicial (capa + anexos/despachos) no sistema interno é feita manualmente pela funcionária de triagem.
  2. **100% rede local e sigilo institucional:** processos trazem dados pessoais e classificação `Restrito`/`Sigiloso`. Nenhum arquivo, texto ou metadado pode trafegar para APIs de IA em nuvem, CDNs externos ou serviços fora da infraestrutura da PCCE.
  3. **Hardware modesto:** o container rodará em computador comum do gabinete, sem GPU dedicada.
  4. **Distribuição manual assistida:** a funcionária de triagem decide e escolhe manualmente o analista para cada processo (com auxílio visual de carga atual, sugestão opcional de menor carga e destaque automático de retorno de NUP). O Chefe de Gabinete tem visão global e pode reatribuir qualquer processo a qualquer momento.
  5. **Processos que vão e voltam:** um mesmo NUP frequentemente sai do gabinete para outra unidade (ex.: ASJUR, COGEP, DPC) e retorna dias depois. O sistema deve reconhecer o NUP repetido automaticamente, versionar o PDF atualizado e facilitar a devolução ao último responsável.
  6. **Fura-fila por urgência:** processos urgentes devem aparecer no topo das filas e destacar-se nas notificações.

---

## 2. Escopo da v1 (Objetivos e Não-Objetivos)

### Dentro do Escopo
- Upload individual e **em lote** (arrasta-e-solta) de PDFs vindos do Suite.
- Extração estruturada local e rápida de metadados da capa padrão do Suite (`NUP`, `Data/hora de abertura`, `Assunto`, `Órgão/Unidade de abertura`, `Interessado`, `Nível de acesso`, `Nível de prioridade`, `Situação atual`, `Unidade atual`) e de folhas de despacho/encaminhamento, com normalização de artefatos de kerning e leitura em duas colunas.
- **Fallback automático de OCR** com Tesseract apenas quando o PDF vier escaneado (texto nativo insuficiente).
- Indexação de texto completo em **SQLite FTS5** com remoção de acentos e busca segura para NUPs pontuados.
- Reconhecimento automático de **retorno de processo pelo NUP** (incremento de entradas, preservação de histórico e sugestão de 1 clique para devolver ao último responsável).
- Tela dividida de triagem (visualizador de PDF embutido + ficha pré-preenchida + carga ao vivo dos analistas + sugestão opcional de menor carga + botão "Confirmar e ir para o próximo").
- Controle de disponibilidade dos analistas (`ATIVO`, `FERIAS`, `AFASTADO`) para evitar distribuição indevida.
- Fila individual do analista ordenada por urgência e prazo, atualização de status e registro de despachos/anotações internas.
- Painel executivo do Chefe de Gabinete com visão de equipe, atrasos, urgências, busca global e reatribuição rápida.
- Controle de acesso por perfil (`ADMIN`, `TRIADOR`, `ANALISTA`) protegendo processos e PDFs `Restrito` de visualizações por analistas não vinculados.
- Notificações em tempo real dentro do sistema via **Server-Sent Events (SSE)** e suporte opcional a e-mail institucional via **SMTP interno**.
- Trilha completa de auditoria e geração de **backup consistente em `.tar.gz`** (banco + PDFs).

### Fora do Escopo (v1)
- Integração direta/scraping autenticado no portal `suite.ce.gov.br`.
- Modelos de LLM locais pesados (incompatível com máquina comum sem GPU).
- Processos criminais/judiciais do SIP ou PJe.
- Dependências externas de frontend (CDNs de fontes, JS ou CSS).

---

## 3. Decisão Arquitetural

Foram avaliadas três abordagens:

| Opção | Arquitetura | Prós | Contras | Decisão |
|---|---|---|---|---|
| **Opção 1** | **Monólito 100% Python em container único** (`FastAPI + Jinja2 + CSS/JS locais + SQLite WAL/FTS5 + PyMuPDF + Tesseract`) | ~150–250 MB de RAM; zero build Node/TS; backup de 1 diretório (`data/`); SQLite WAL atende com folga ~20 usuários e ~100 processos/dia | Interações de UI muito complexas exigem JS vanilla pontual | **Escolhida** |
| Opção 2 | FastAPI + React/TypeScript (SPA) + SQLite em container único | UX mais rica para drag-and-drop avançado | Mantém dois ecossistemas (Python + Node/TS) | Descartada |
| Opção 3 | FastAPI + React/TypeScript + PostgreSQL (Docker Compose) | Banco corporativo para multi-órgãos | Operação/backup mais complexos para 1 gabinete (~20 usuários) | Descartada |

---

## 4. Modelo de Dados e Ciclo de Vida

### Entidades Principais (`SQLite WAL + FTS5`)
1. **`usuarios`:** `id`, `username`, `nome_completo`, `email`, `senha_hash` (scrypt), `papel` (`ADMIN` | `TRIADOR` | `ANALISTA`), `disponibilidade` (`ATIVO` | `FERIAS` | `AFASTADO`), `ativo`, `criado_em`.
2. **`sessoes`:** `token_hash` (SHA-256 do cookie), `usuario_id`, `csrf_token`, `criado_em`, `expira_em`.
3. **`processos`:** `id`, `nup` (único), `nup_digitos` (17 dígitos), `assunto`, `categoria_interna`, `interessado`, `orgao_origem`, `unidade_atual`, `nivel_acesso`, `prioridade` (`NORMAL` | `ALTA` | `URGENTE`), `status`, `prazo` (`YYYY-MM-DD`), `responsavel_id`, `ultimo_responsavel_id`, `criado_por_id`, `qtd_entradas`, `foi_retorno`, `data_abertura_suite`, `texto_extraido`, `usou_ocr`, `observacao_atual`, `criado_em`, `atualizado_em`, `distribuido_em`, `concluido_em`.
4. **`processo_arquivos`:** `id`, `processo_id`, `versao`, `nome_original`, `caminho_relativo`, `sha256`, `tamanho_bytes`, `num_paginas`, `usou_ocr`, `enviado_por_id`, `criado_em`.
5. **`auditoria`:** `id`, `processo_id`, `usuario_id`, `acao`, `resumo`, `detalhes_json`, `criado_em`.
6. **`notificacoes`:** `id`, `usuario_id`, `processo_id`, `tipo`, `titulo`, `mensagem`, `lida`, `criado_em`.
7. **`processos_fts`:** tabela virtual `FTS5` (`unicode61 remove_diacritics 2`) indexando NUP, assunto, categoria interna, interessado, órgão de origem, observações e texto extraído.

### Estados do Processo
```text
[Upload PDF] -> AGUARDANDO_DISTRIBUICAO -> NA_FILA -> EM_ANALISE <-> AGUARDANDO_RETORNO -> CONCLUIDO
                      ^                                                                       |
                      +---------------- (Novo upload do mesmo NUP = Retorno) -----------------+
```

---

## 5. Regras de Parser de PDF do Suite

1. **Capa do Suite (Página 1):** separação geométrica de blocos (`page.get_text("blocks")`) entre faixa superior, coluna esquerda (`x0 < 55%` da largura) e coluna direita (`x0 >= 55%`) para evitar mistura de `Órgão/Interessado` com `Nível de acesso/Prioridade`.
2. **Normalização de kerning:** correção de quebras como `Assunt o`, `Ó rgão`, `Situaç ão`, `Ní vel` antes da extração por rótulo.
3. **Prioridade de captura do NUP:**
   1. Título/cabeçalho da Página 1 (`NUP NNNNN.NNNNNN/AAAA-DD`), evitando falsos positivos com NUPs citados no corpo de requerimentos (`Ref. ao NUP nº ...`).
   2. Cabeçalho superior das páginas subsequentes.
   3. Sequência de 17 dígitos no nome do arquivo PDF.
   4. Identificador provisório `SEM-NUP-YYYYMMDD-XXXX` caso seja documento avulso sem NUP.
4. **Folha de Informação e Despacho / Termo de Encaminhamento:** suporte direto quando o PDF não incluir a capa do Suite.
5. **Fallback OCR:** se as 3 primeiras páginas tiverem menos de 40 caracteres úteis, rasteriza até 10 páginas em 200 DPI e aciona `tesseract` (usando `por` se instalado no container, ou `eng` em fallback).

---

## 6. Segurança, Perfis e Rede Local

- **Zero CDN / CSP estrita:** `default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'`.
- **Senhas:** `hashlib.scrypt` com salt aleatório por usuário.
- **Sessão & CSRF:** cookie `HttpOnly`, `SameSite=Lax`, validação de token CSRF em todas as ações `POST`.
- **Matriz de Acesso (RBAC):**
  - `ADMIN` (Chefe de Gabinete): visão total, painel da equipe, reatribuição, disponibilidade, usuários, auditoria, backups.
  - `TRIADOR` (Funcionária de Entrada): upload individual/lote, fila de triagem, distribuição manual assistida, visualização e reatribuição na triagem.
  - `ANALISTA` (~18 servidores): acesso restrito aos processos atualmente sob sua responsabilidade ou nos quais já atuou anteriormente (`403 Forbidden` ao tentar abrir ficha ou PDF de terceiros).

---

## 7. Operação no Container Local e Backup

- **Imagem Docker:** `python:3.14-slim` + `tesseract-ocr` + `tesseract-ocr-por`, usuário não-root, healthcheck em `/healthz`.
- **Volume persistente único:** `./data:/app/data` (contendo `sistema.db`, `pdfs/` organizados por processo/versão e `backups/`).
- **Backup consistente:** comando `sistema-policia backup` ou botão no painel Admin executa `sqlite3.Connection.backup()` (seguro com WAL ativo) e gera `.tar.gz` com banco + arquivos PDF.

---

## 8. Checklist de Implementação e Validação

- [x] Levantamento de requisitos, arquitetura e análise do fluxo Suite/PCCE
- [x] Inicialização do repositório e documentação de planejamento (`docs/PLANEJAMENTO.md`)
- [x] Configuração, banco SQLite (WAL + FTS5) e segurança (`config.py`, `db.py`, `security.py`)
- [x] Motor de extração Suite + fallback OCR (`parser_suite.py`) e testes unitários
- [x] Camada de serviços (`usuarios.py`, `notificacoes.py`, `processos.py`)
- [x] Interface web FastAPI/Jinja2 100% local (Painel, Triagem, Fila, Catálogo, Ficha, Admin, SSE)
- [x] Empacotamento Docker, CLI, testes E2E completos e verificação final

---

## 9. Evoluções Implementadas (v2)

Após o uso inicial e análise de processos reais do Suite (como intimações com assunto genérico e prazos próprios na capa), foram incorporadas as seguintes evoluções:

1. **Catalogação obrigatória e etiquetas gerenciáveis:**
   - Separação de `assunto` (original do Suite) e `resumo_gabinete` (obrigatório antes de distribuir qualquer processo, tanto na entrada unitária quanto em lote).
   - Tabelas `etiquetas` e `processo_etiquetas` com etiquetas coloridas gerenciadas pelo `ADMIN` em `/admin/etiquetas`, mantendo a etiqueta **`Outros`** fixa com campo complementar (`etiqueta_outros_texto`).
   - Captação automática de `Prazo` da capa/despacho do Suite (editável) e sugestão de trecho inicial (`trecho_sugerido`).
2. **Modo Consulta (padrão) vs. Modo Edição para o `ADMIN`:**
   - O Chefe de Gabinete acessa por padrão uma visão minimalista focada em pesquisa e acompanhamento, podendo alternar com 1 clique para o **Modo Edição** quando precisar distribuir, cadastrar ou alterar configurações.
3. **Confirmação explícita ao subir PDF de NUP já catalogado:**
   - Detecção prévia e fila `atualizacoes_pendentes` com opção `Sim | Cancelar`; quando confirmado em processo ainda em andamento, atualiza a versão do PDF mantendo o mesmo analista e notificando-o.
4. **Motor de busca avançado e refinamento visual:**
   - Ranking BM25 ponderado no FTS5 (`NUP` → `Resumo` → `Etiquetas` → `Interessado` → `Assunto` → `PDF`), snippets seguros com `<mark>`, busca parcial por dígitos do NUP, busca global `Ctrl+K` (`/api/busca-rapida`), filtros combinados por etiqueta/período/prazo/ordenação, botão Copiar NUP em HTTP LAN, prazos humanizados, barras visuais de carga e gaveta retrátil de upload na triagem.
