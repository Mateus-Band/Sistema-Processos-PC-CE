@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

where uv >nul 2>&1
if errorlevel 1 (
    echo [ERRO] O gerenciador 'uv' nao foi encontrado no PATH.
    echo Instale o 'uv' conforme o GUIA_INSTALACAO_MANUTENCAO.pdf e tente novamente.
    pause
    exit /b 1
)

echo Iniciando Catalogacao Gabinete PC-CE...
echo Para encerrar o servidor manual, pressione CTRL+C nesta janela.
echo.

uv run sistema-policia serve
if errorlevel 1 (
    echo.
    echo [ERRO] O servidor foi encerrado com erro.
    pause
    exit /b 1
)
