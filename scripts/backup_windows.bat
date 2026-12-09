@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

where uv >nul 2>&1
if errorlevel 1 (
    echo [ERRO] O gerenciador 'uv' nao foi encontrado no PATH.
    pause
    exit /b 1
)

echo Gerando backup consistente do banco SQLite e dos PDFs...
uv run sistema-policia backup
if errorlevel 1 (
    echo.
    echo [ERRO] Falha ao gerar o backup.
    pause
    exit /b 1
)

echo.
echo Backup concluido! Verifique os arquivos na pasta "data\backups".
pause
