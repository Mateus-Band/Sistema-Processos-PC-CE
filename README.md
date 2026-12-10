# Sistema Interno de Catalogação e Distribuição de Processos (PCCE/GABDG)

Aplicação web local (100% na rede interna da PCCE, compatível com **Windows Nativo** e **Linux Nativo**) para catalogar PDFs de processos administrativos vindos do **Suite**, detectar atualizações de NUP, apoiar a distribuição manual entre os analistas e administradores do gabinete e dar visibilidade total de prazos, despachos e urgências.

Consulte o planejamento completo em [docs/PLANEJAMENTO.md](docs/PLANEJAMENTO.md), o guia técnico de instalação e manutenção em [GUIA_INSTALACAO_MANUTENCAO.pdf](GUIA_INSTALACAO_MANUTENCAO.pdf) e o tutorial prático para a equipe em [TUTORIAL.pdf](TUTORIAL.pdf).

## Principais Funcionalidades

- **Extração automática do Suite:** leitura de capa em 2 colunas (`NUP`, `Assunto`, `Interessado`, `Órgão/Unidade`, `Nível de acesso`, `Prioridade`, `Prazo`) e folhas de despacho, com fallback automático via **Tesseract OCR** para PDFs escaneados.
- **Triagem rápida (~100 processos/dia):** upload individual ou em lote (drag-and-drop), prévia do PDF lado a lado com a ficha pré-preenchida, descrição resumida obrigatória para busca, quadro ao vivo com carga da equipe e confirmação encadeada para o próximo item da fila.
- **Processos semelhantes e vínculos:** detecção automática de processos parecidos já catalogados via FTS5 durante a catalogação, com atalhos para usar o mesmo responsável ou vincular processos relacionados.
- **Detecção de processos já catalogados:** ao anexar um PDF cujo NUP já existe no sistema, solicita confirmação explícita (`Sim | Cancelar`) para versionar o documento e atualizar metadados sem duplicar registros.
- **Despachos para outros setores e aba `Despachos`:** popup na ficha do processo com lista de setores configurada pelos ADMs, anotação obrigatória, prazo de retorno e acompanhamento completo de ida e volta.
- **Notificações alarmantes com som e soneca:** alertas de prazos próximos/atrasados, urgências e retornos de despacho com alarme sonoro offline, comentário obrigatório registrado no histórico e adiamento (soneca) de 2h, 4h ou até amanhã.
- **Perfis e Modo Edição (`ADMIN`):** acesso operacional unificado para `ANALISTA`, `CATALOGADOR` e `ADMIN`, mantendo exclusivas de `ADMIN` a gestão de equipe (com múltiplos ADMs e proteção ao ADM principal), etiquetas, setores, auditoria e backup — além do **Modo Consulta / Modo Edição** para manter limpa a interface diária do administrador.
- **Busca textual completa:** pesquisa em SQLite `FTS5` com relevância `BM25`, snippets destacados, insensibilidade a acentos, busca parcial de NUP e filtros combinados.
- **Backup Local:** alertas ao vivo via SSE, envio opcional por SMTP interno e cópia consistente online do SQLite WAL + PDFs em `.tar.gz`.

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

## Testes Automatizados

```bash
uv run pytest -v
```
