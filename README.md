# Sistema Interno de Catalogação e Distribuição de Processos (Suite — PCCE/GABDG)

Aplicação web local (container único, 100% na rede interna da PCCE) para catalogar PDFs de processos administrativos vindos do **Suite**, detectar retornos de NUP, apoiar a distribuição manual entre os analistas do gabinete e dar visibilidade total de prazos e urgências ao Chefe de Gabinete.

Consulte o planejamento completo em [docs/PLANEJAMENTO.md](docs/PLANEJAMENTO.md) e o tutorial ilustrado para Windows em [GUIA_INSTALACAO_MANUTENCAO_WINDOWS.pdf](GUIA_INSTALACAO_MANUTENCAO_WINDOWS.pdf).

## Principais Funcionalidades

- **Extração automática do Suite:** leitura de capa em 2 colunas (`NUP`, `Assunto`, `Interessado`, `Órgão/Unidade`, `Nível de acesso`, `Prioridade`) e folhas de despacho, com fallback automático via **Tesseract OCR** para PDFs escaneados.
- **Triagem rápida (~100 processos/dia):** upload individual ou em lote (drag-and-drop), prévia do PDF lado a lado com a ficha pré-preenchida, quadro ao vivo com carga dos analistas, botão opcional de sugestão de menor carga e confirmação encadeada para o próximo item da fila.
- **Detecção de retorno de NUP:** quando um NUP já catalogado volta ao gabinete, o sistema versiona o novo PDF, marca como retorno e destaca o último responsável para devolução com 1 clique.
- **Fura-fila e prazos:** ordenação automática priorizando `URGENTE`, `ALTA` e prazos mais curtos.
- **Busca textual completa:** pesquisa em SQLite `FTS5` (insensível a acentos e segura para NUPs pontuados) dentro dos metadados, observações e texto completo dos PDFs.
- **Perfis e sigilo (`Restrito`/`Sigiloso`):** `ADMIN` (Chefe de Gabinete), `TRIADOR` (Entrada/Distribuição) e `ANALISTA` (vê somente os processos sob sua responsabilidade ou em que já atuou).
- **Notificações:** alertas ao vivo no navegador via Server-Sent Events (SSE) + envio opcional por e-mail SMTP institucional.
- **Backup seguro:** cópia consistente online do SQLite WAL + PDFs em `.tar.gz`.

## Execução Local (Desenvolvimento)

Requer Python 3.14+ e `uv`:

```bash
uv sync
uv run sistema-policia
```

Acesse `http://127.0.0.1:3000` (login padrão inicial: `chefe` / `trocar123` — altere imediatamente em **Minha Conta**).

## Execução em Container Local (Produção no Gabinete)

1. Copie `.env.example` para `.env` e altere `ADMIN_INITIAL_PASSWORD` (e configure SMTP caso utilize envio de e-mail interno):
   ```bash
   cp .env.example .env
   ```
2. Suba o container:
   ```bash
   docker compose up -d --build
   ```
3. Os dados (`sistema.db`, `pdfs/` e `backups/`) ficam persistidos em `./data`.

## Backup Manual / Agendado

```bash
uv run sistema-policia backup
# ou via painel web: Equipe & Backup -> Gerar e Baixar Backup Completo (.tar.gz)
```

## Testes Automatizados

```bash
uv run pytest -v
```
