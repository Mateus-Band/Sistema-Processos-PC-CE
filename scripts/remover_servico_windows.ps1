#Requires -Version 5.1
<#
.SYNOPSIS
Para e remove a tarefa agendada de inicialização automática do Catalogação Gabinete PC-CE.
Nunca apaga a pasta data\ nem o arquivo .env.
#>

$ErrorActionPreference = "Stop"

$Identidade = [Security.Principal.WindowsIdentity]::GetCurrent()
$PrincipalAtual = New-Object Security.Principal.WindowsPrincipal($Identidade)
if (-not $PrincipalAtual.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "[ERRO] Execute este script no PowerShell aberto como Administrador." -ForegroundColor Red
    exit 1
}

$TaskName = "PCCE-Catalogacao-Gabinete"
$Tarefa = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

if ($Tarefa) {
    if ($Tarefa.State -eq "Running") {
        Write-Host "==> Parando tarefa '$TaskName'..." -ForegroundColor Cyan
        Stop-ScheduledTask -TaskName $TaskName
        Start-Sleep -Seconds 2
    }
    Write-Host "==> Removendo tarefa agendada '$TaskName'..." -ForegroundColor Cyan
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "[OK] Inicialização automática removida. Seus dados na pasta 'data\' foram preservados." -ForegroundColor Green
} else {
    Write-Host "[INFO] A tarefa '$TaskName' não está instalada neste computador." -ForegroundColor Yellow
}

$Regras = Get-NetFirewallRule -DisplayName "PCCE-Catalogacao-Gabinete*" -ErrorAction SilentlyContinue
if ($Regras) {
    Write-Host ""
    Write-Host "[DICA] Caso também deseje fechar a porta no Firewall do Windows, execute:" -ForegroundColor DarkGray
    Write-Host '  Remove-NetFirewallRule -DisplayName "PCCE-Catalogacao-Gabinete*"' -ForegroundColor White
}
