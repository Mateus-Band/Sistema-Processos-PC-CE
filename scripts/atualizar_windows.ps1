#Requires -Version 5.1
<#
.SYNOPSIS
Atualiza o sistema com segurança no Windows nativo:
1. Para o serviço em segundo plano (se instalado);
2. Gera backup consistente antes da atualização;
3. Executa 'git pull --ff-only' e 'uv sync --no-dev';
4. Reinicia o serviço e valida '/healthz'.
#>

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$UvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $UvCmd) {
    Write-Host "[ERRO] O comando 'uv' não foi encontrado no PATH." -ForegroundColor Red
    exit 1
}

$GitCmd = Get-Command git -ErrorAction SilentlyContinue
if (-not $GitCmd) {
    Write-Host "[ERRO] O comando 'git' não foi encontrado no PATH." -ForegroundColor Red
    exit 1
}

$Porta = 3000
$EnvFile = Join-Path $RepoRoot ".env"
if (Test-Path $EnvFile) {
    Get-Content $EnvFile | ForEach-Object {
        if ($_ -match '^\s*SISTEMA_PORT\s*=\s*(\d+)\s*$') {
            $Porta = [int]$Matches[1]
        }
    }
}

$TaskName = "PCCE-Catalogacao-Gabinete"
$Tarefa = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$EstavaRodando = $false

if ($Tarefa) {
    $Identidade = [Security.Principal.WindowsIdentity]::GetCurrent()
    $PrincipalAtual = New-Object Security.Principal.WindowsPrincipal($Identidade)
    if (-not $PrincipalAtual.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Host "[ERRO] A tarefa '$TaskName' está instalada. Execute a atualização no PowerShell como Administrador." -ForegroundColor Red
        exit 1
    }
}

if ($Tarefa -and $Tarefa.State -eq "Running") {
    $EstavaRodando = $true
    Write-Host "==> Parando o serviço '$TaskName' temporariamente..." -ForegroundColor Cyan
    Stop-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 2
}

Write-Host "==> Gerando backup preventivo antes da atualização..." -ForegroundColor Cyan
& $UvCmd.Source run sistema-policia backup
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERRO] O backup preventivo falhou. Atualização cancelada." -ForegroundColor Red
    if ($EstavaRodando) {
        Start-ScheduledTask -TaskName $TaskName
    }
    exit 1
}

Write-Host "==> Baixando atualização do repositório (git pull --ff-only)..." -ForegroundColor Cyan
& $GitCmd.Source pull --ff-only
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERRO] Falha no 'git pull --ff-only'. Resolva o estado do Git antes de continuar." -ForegroundColor Red
    if ($EstavaRodando) {
        Start-ScheduledTask -TaskName $TaskName
    }
    exit 1
}

Write-Host "==> Atualizando dependências (uv sync --no-dev)..." -ForegroundColor Cyan
& $UvCmd.Source sync --no-dev
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERRO] Falha ao executar 'uv sync --no-dev'." -ForegroundColor Red
    exit 1
}

if ($Tarefa) {
    Write-Host "==> Reiniciando o serviço '$TaskName'..." -ForegroundColor Cyan
    Start-ScheduledTask -TaskName $TaskName

    $Saudavel = $false
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 1
        try {
            $Resp = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Porta/healthz" -TimeoutSec 2
            if ($Resp.StatusCode -eq 200) {
                $Saudavel = $true
                break
            }
        } catch {
            # Aguarda servidor subir
        }
    }

    if ($Saudavel) {
        Write-Host "[OK] Sistema atualizado e ativo em http://127.0.0.1:$Porta" -ForegroundColor Green
    } else {
        Write-Host "[AVISO] Atualizado e tarefa reiniciada, mas /healthz não respondeu em 15s." -ForegroundColor Yellow
    }
} else {
    Write-Host "[OK] Atualização concluída! Inicie o sistema com '.\scripts\iniciar_windows.bat'." -ForegroundColor Green
}
