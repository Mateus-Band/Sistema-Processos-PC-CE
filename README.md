# Sistema Interno de Catalogação e Distribuição de Processos (PCCE/GABDG)

Aplicação web local (100% na rede interna da PCCE, compatível com **Windows Nativo** e **Linux** via Docker ou execução direta) para catalogar PDFs de processos administrativos vindos do **Suite**, detectar atualizações de NUP, apoiar a distribuição manual entre os analistas do gabinete e dar visibilidade total de prazos e urgências ao Chefe de Gabinete.

Consulte o planejamento completo em [docs/PLANEJAMENTO.md](docs/PLANEJAMENTO.md), o guia técnico de instalação e manutenção (Windows e Linux) em [GUIA_INSTALACAO_MANUTENCAO.pdf](GUIA_INSTALACAO_MANUTENCAO.pdf) e o tutorial prático para Triagem e Analistas em [TUTORIAL.pdf](TUTORIAL.pdf).

## Principais Funcionalidades

- **Extração automática do Suite:** leitura de capa em 2 colunas (`NUP`, `Assunto`, `Interessado`, `Órgão/Unidade`, `Nível de acesso`, `Prioridade`, `Prazo`) e folhas de despacho, com fallback automático via **Tesseract OCR** para PDFs escaneados.
- **Triagem rápida (~100 processos/dia):** upload individual ou em lote (drag-and-drop), prévia do PDF lado a lado com a ficha pré-preenchida, descrição resumida obrigatória para busca, quadro ao vivo com carga dos analistas e confirmação encadeada para o próximo item da fila.
- **Detecção de processos já catalogados:** ao anexar um PDF cujo NUP já existe no sistema, solicita confirmação explícita (`Sim | Cancelar`) para versionar o documento e atualizar metadados sem duplicar registros.
- **Modo Consulta vs. Modo Edição (`ADMIN`):** visão enxuta para buscas no dia a dia do Chefe de Gabinete, com ativação sob demanda do modo de edição para equipe, etiquetas e triagem.
- **Fura-fila e prazos:** ordenação automática priorizando `URGENTE`, `ALTA` e prazos mais curtos, além de etiquetas customizáveis pelo administrador e opção `Outros`.
- **Busca textual completa:** pesquisa em SQLite `FTS5` com relevância `BM25`, snippets destacados, insensibilidade a acentos, busca parcial de NUP e filtros combinados.
- **Perfis e sigilo (`Restrito`/`Sigiloso`):** `ADMIN` (Chefe de Gabinete), `TRIADOR` (Entrada/Distribuição) e `ANALISTA` (vê somente os processos sob sua responsabilidade ou em que já atuou).
- **Notificações e Backup:** alertas ao vivo no navegador via SSE, envio opcional por SMTP interno e cópia consistente online do SQLite WAL + PDFs em `.tar.gz`.

## Formas de Execução

> Em qualquer modalidade, copie `.env.example` para `.env`, defina uma senha forte em `ADMIN_INITIAL_PASSWORD` e mantenha `SISTEMA_DATA_DIR=./data`. O login padrão inicial é `chefe` — altere imediatamente em **Minha Conta**.

### 1. Windows Nativo (Recomendado em PC comum de gabinete — sem WSL/Docker)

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

### 2. Linux com Docker + Docker Compose

1. Copie `.env.example` para `.env` e ajuste `ADMIN_INITIAL_PASSWORD`:
   ```bash
   cp .env.example .env
   ```
2. Suba o container:
   ```bash
   docker compose up -d --build
   ```
3. Para gerar backup pelo container:
   ```bash
   docker compose exec -T sistema-gabinete sistema-policia backup
   ```

### 3. Linux Nativo (Desenvolvimento ou Produção sem Docker)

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
