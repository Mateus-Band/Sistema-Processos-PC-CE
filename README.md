# Catalogação Gabinete PC-CE

Aplicação web interna (100% na rede local da Polícia Civil do Ceará — PCCE/GABDG, compatível com **Windows Nativo** e **Linux Nativo**) para catalogar PDFs de processos administrativos vindos do **Suite**, detectar processos semelhantes e atualizações de NUP, apoiar a distribuição entre analistas e administradores e dar controle completo de prazos, despachos externos e urgências.

Consulte o planejamento completo em [docs/PLANEJAMENTO.md](docs/PLANEJAMENTO.md), o guia técnico de instalação e manutenção em [GUIA_INSTALACAO_MANUTENCAO.pdf](GUIA_INSTALACAO_MANUTENCAO.pdf), o manual de backups e restauração em [BACKUPS.pdf](BACKUPS.pdf) e o tutorial prático para a equipe em [TUTORIAL.pdf](TUTORIAL.pdf).

## Funcionalidades da Plataforma

### Entrada, Leitura de PDF e Catalogação
- **Extração automática do Suite:** leitura geométrica de capa em 2 colunas (`NUP`, `Assunto`, `Interessado`, `Órgão/Unidade`, `Nível de acesso`, `Prioridade`, `Prazo`) e folhas de despacho.
- **OCR automático para PDFs escaneados:** acionamento automático do **Tesseract OCR** (`por`) com prévia e selo `OCR` quando o PDF for imagem.
- **Entrada Unitária e em Lote:** upload individual (com prévia do PDF lado a lado e leitura imediata) ou em lote (drag-and-drop para fila de catalogação).
- **Resumo obrigatório e sugestão de texto:** exigência de *Resumo / Descrição do Gabinete* para facilitar buscas futuras, com botão para aproveitar o trecho inicial extraído do PDF.
- **Etiquetas configuráveis e prazos rápidos:** etiquetas gerenciadas pelos ADMs (incluindo opção `Outros` com campo descritivo) e atalhos rápidos de prazo (`+2d`, `+5d`, `+10d`, `+15d`).

### Semelhantes, Vínculos e Atualizações de NUP
- **Detecção de processos semelhantes:** busca automática em tempo real (via FTS5) durante o preview, digitação do resumo ou revisão de lote, com atalhos para **Usar mesmo responsável** e **Vincular como relacionado**.
- **Processos Relacionados:** vínculo bidirecional exibido na ficha dos processos conectados, com vinculação manual por NUP ou remoção a qualquer momento.
- **Detecção de NUP já catalogado (sem duplicar):** ao subir um PDF existente, solicita confirmação (`Sim | Cancelar`) para versionar o documento (`v1`, `v2`, `v3`...) no visualizador embutido, mantendo com o analista atual (se em aberto) ou reabrindo como **Retorno** (se concluído).

### Distribuição e Acompanhamento Diário
- **Quadro ao vivo da equipe:** lista carga atual (abertos, urgentes, atrasados), disponibilidade (`Ativo`, `Férias`, `Afastado`) de Analistas e ADMs e sugestão ponderada de menor carga, com atalho `Ctrl+Enter` para distribuir e avançar na fila.
- **Painel Gabinete:** KPIs em tempo real (aguardando distribuição, em andamento, urgentes, vencidos, vencendo em 48h, entradas/concluídos hoje e despachos externos).
- **Minha Fila (Fura-fila) e Ficha do Processo:** ordenação automática por prioridade (`Urgente` → `Alta` → prazo), botão **Copiar NUP** em 1 clique, registro de andamentos/despachos internos e reatribuição/edição completa.

### Despachos Externos e Aba `Despachos`
- **Despachar para Outro Setor:** botão destacado na ficha do processo que abre popup exigindo **Setor de destino** (da lista oficial cadastrada pelos ADMs), **Anotação** obrigatória e **Prazo de volta** opcional, ajustando automaticamente o status para `Aguardando Retorno`.
- **Aba dedicada `Despachos`:** painel de acompanhamento (*Em Trânsito* vs *Retornados*) com filtros por setor, busca e prazo de volta, além de botão **Registrar Retorno** (ou retorno automático ao subir PDF atualizado na Triagem), devolvendo o processo para `Em Análise` com o mesmo responsável.

### Busca Inteligente
- **Busca Global Rápida (`Ctrl+K` ou `/`):** pesquisa instantânea em qualquer tela a partir de 2 caracteres.
- **Catálogo & Busca (`SQLite FTS5` + `BM25`):** pesquisa no NUP (inclusive parcial), resumo, interessado, etiquetas, observações e texto completo dos PDFs, com snippets destacados, insensibilidade a acentos e filtros combinados (etiqueta, status, prioridade, responsável, prazo, período, retornos e ordenação).

### Notificações e Alertas Alarmantes
- **Alertas em tempo real (SSE + SMTP opcional):** avisos ao vivo de novas atribuições, retornos, urgências e atualizações de PDF.
- **Popup alarmante com som e Soneca:** alerta sonoro offline (Web Audio API) para prazos próximos/atrasados, retornos de despacho e urgências (notificando o responsável e os ADMs nos casos críticos), exigindo **comentário de atualização** (salvo no histórico) antes de adiar (`Adiar 2h`, `Adiar 4h` ou `Até amanhã`).

### Perfis, Segurança e Operação Local
- **Acesso operacional unificado vs. Gestão ADM:** `Analista`, `Catalogador` e `Administrador` compartilham todas as telas operacionais; apenas `ADMIN` gerencia equipe (suportando múltiplos ADMs e proteção ao ADM principal contra alteração/desativação/reset por terceiros), etiquetas, setores, auditoria e backup.
- **Modo Consulta vs. Modo Edição (`ADMIN`):** visão diária enxuta para os administradores, liberando telas e controles de edição sob demanda.
- **Segurança, Auditoria e Backup:** sessões server-side (`scrypt`), proteção CSRF, cabeçalhos CSP offline, log completo de auditoria e backup consistente online em `.tar.gz` (`sistema.db` WAL + `pdfs/`), 100% em rede interna.

## Formas de Execução

> Em qualquer modalidade, copie `.env.example` para `.env`, defina uma senha forte em `ADMIN_INITIAL_PASSWORD` e mantenha `SISTEMA_DATA_DIR=./data`. O login padrão inicial é `chefe` — altere imediatamente em **Minha Conta**.

### 1. Windows Nativo (Recomendado em PC comum de gabinete)

Requer [uv](https://docs.astral.sh/uv/) e Git para Windows *(e Tesseract OCR opcional com idioma `por`)*.

1. Sincronize o ambiente e faça um primeiro teste:
   ```powershell
   uv sync --no-dev
   .\scripts\iniciar_windows.bat
   ```
2. Para iniciar automaticamente no boot do Windows em segundo plano e liberar a porta `3000` no firewall, abra o **PowerShell como Administrador** e rode:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\instalar_servico_windows.ps1
   ```
3. Scripts disponíveis em `scripts/`:
   - `iniciar_windows.bat` — execução manual em console.
   - `backup_windows.bat` — backup consistente imediato em `data\backups\`.
   - `instalar_servico_windows.ps1` — inicialização automática no boot + firewall.
   - `atualizar_windows.ps1` — backup preventivo + `git pull` + `uv sync --no-dev` + reinício.
   - `remover_servico_windows.ps1` — remove a tarefa agendada sem apagar `data\`.

### 2. Linux Nativo (Desenvolvimento ou Produção)

Requer Python 3.14+ (gerenciado automaticamente pelo `uv`):

```bash
uv sync
uv run sistema-policia serve
```

Acesse `http://127.0.0.1:3000`. Os dados (`sistema.db`, `pdfs/`, `pendentes/` e `backups/`) ficam persistidos em `./data`.

## Backup Manual / Agendado

```bash
uv run sistema-policia backup
# ou via painel web: Equipe & Backup -> Gerar e Baixar Backup Completo (.tar.gz)
```

Veja o passo a passo completo de agendamento diário, retenção, verificação de integridade e restauração em [BACKUPS.pdf](BACKUPS.pdf).

## Testes Automatizados

```bash
uv run pytest -v
```

## Licença
Copyright © 2026 Mateus Bandeira. Todos os direitos reservados.
Disponível apenas para visualização. Se deseja modificar ou utilizar de alguma forma, entrar em contato com o dono do repositório.
