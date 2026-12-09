#Requires -Version 5.1
<#
.SYNOPSIS
Instala o servidor Catalogação Gabinete PC-CE para iniciar automaticamente no boot do Windows
via Agendador de Tarefas (sem WSL e sem Docker) e libera a porta no Firewall do Windows.
#>

$ErrorActionPreference = "Stop"

$Identidade = [Security.Principal.WindowsIdentity]::GetCurrent()
$PrincipalAtual = New-Object Security.Principal.WindowsPrincipal($Identidade)
if (-not $PrincipalAtual.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[ERRO] Execute este script no PowerShell aberto como Administrador." -ForegroundColor Red
    Write-Host "Clique com o botão direito no PowerShell -> 'Executar como administrador'." -ForegroundColor Yellow
    exit 1
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$UvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $UvCmd) {
    Write-Host "[ERRO] O comando 'uv' não foi encontrado no PATH." -ForegroundColor Red
    Write-Host "Instale o 'uv' conforme o GUIA_INSTALACAO_MANUTENCAO.pdf e reabra o PowerShell." -ForegroundColor Yellow
    exit 1
}

$EnvFile = Join-Path $RepoRoot ".env"
$EnvExample = Join-Path $RepoRoot ".env.example"
$CriouEnvAgora = $false
if (-not (Test-Path $EnvFile)) {
    if (Test-Path $EnvExample) {
        Copy-Item $EnvExample $EnvFile
        $CriouEnvAgora = $true
        Write-Host "[AVISO] Arquivo .env criado a partir de .env.example." -ForegroundColor Yellow
    } else {
        Write-Host "[ERRO] Arquivo .env.example não encontrado em $RepoRoot." -ForegroundColor Red
        exit 1
    }
}

$Porta = 3000
Get-Content $EnvFile | ForEach-Object {
    if ($_ -match '^\s*SISTEMA_PORT\s*=\s*(\d+)\s*$') {
        $Porta = [int]$Matches[1]
    }
}

Write-Host "==> Sincronizando ambiente Python e dependências (uv sync --no-dev)..." -ForegroundColor Cyan
& $UvCmd.Source sync --no-dev
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERRO] Falha ao executar 'uv sync --no-dev'." -ForegroundColor Red
    exit 1
}

$ExeVenv = Join-Path $RepoRoot ".venv\Scripts\sistema-policia.exe"
$PythonVenv = Join-Path $RepoRoot ".venv\Scripts\python.exe"

if (Test-Path $ExeVenv) {
    $AcaoExe = $ExeVenv
    $AcaoArgs = "serve"
} elseif (Test-Path $PythonVenv) {
    $AcaoExe = $PythonVenv
    $AcaoArgs = '-c "from sistema_policia import main; main([''serve''])"'
} else {
    $AcaoExe = $UvCmd.Source
    $AcaoArgs = "run --no-sync sistema-policia serve"
}

$TaskName = "PCCE-Catalogacao-Gabinete"
Write-Host "==> Registrando tarefa agendada '$TaskName' para iniciar com o Windows..." -ForegroundColor Cyan

$Action = New-ScheduledTaskAction -Execute $AcaoExe -Argument $AcaoArgs -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable

$TarefaExistente = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($TarefaExistente -and $TarefaExistente.State -eq "Running") {
    Stop-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 2
}

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Principal $Principal `
    -Settings $Settings `
    -Description "Servidor local Catalogação Gabinete PC-CE (Suite/PCCE)" `
    -Force | Out-Null

$RuleName = "PCCE-Catalogacao-Gabinete-$Porta"
if (-not (Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue)) {
    Write-Host "==> Liberando porta TCP $Porta no Firewall do Windows (Perfis Private e Domain)..." -ForegroundColor Cyan
    New-NetFirewallRule `
        -DisplayName $RuleName `
        -Direction Inbound `
        -Protocol TCP `
        -LocalPort $Porta `
        -Action Allow `
        -Profile Private, Domain | Out-Null
} else {
    Write-Host "==> Regra de firewall '$RuleName' já existe." -ForegroundColor DarkGray
}

Write-Host "==> Iniciando o serviço agora..." -ForegroundColor Cyan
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
        # Aguarda servidor terminar de subir
    }
}

Write-Host ""
if ($Saudavel) {
    Write-Host "[OK] Sistema ativo em segundo plano! Acesso local: http://127.0.0.1:$Porta" -ForegroundColor Green
    $IpsLocais = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike "127.*" -and
            $_.IPAddress -notlike "169.254.*" -and
            $_.PrefixOrigin -ne "WellKnown"
        } |
        Select-Object -ExpandProperty IPAddress -Unique
    if ($IpsLocais) {
        Write-Host "Endereços prováveis para outros PCs da rede do gabinete:" -ForegroundColor Green
        foreach ($Ip in $IpsLocais) {
            Write-Host "  -> http://${Ip}:$Porta" -ForegroundColor White
        }
    }
} else {
    Write-Host "[AVISO] Tarefa iniciada, mas http://127.0.0.1:$Porta/healthz ainda não respondeu em 15s." -ForegroundColor Yellow
    Write-Host "Verifique o Agendador de Tarefas ('taskschd.msc') ou teste '.\scripts\iniciar_windows.bat' para ver mensagens." -ForegroundColor Yellow
}

if ($CriouEnvAgora) {
    Write-Host ""
    Write-Host "[IMPORTANTE] Edite o arquivo .env para definir uma senha inicial forte para o administrador e, se desejar, configure o SMTP." -ForegroundColor Yellow
}
