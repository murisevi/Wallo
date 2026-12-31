#requires -Version 5.1
param([switch]$Quitar)

$ErrorActionPreference = 'Stop'
$task = 'WalloCopias'
$base = Join-Path $env:USERPROFILE '.wallo-ssh'
$copies = Join-Path $env:USERPROFILE 'WalloCopias'
if ($Quitar) {
    if (Get-ScheduledTask -TaskName $task -TaskPath '\' -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $task -TaskPath '\'
        Unregister-ScheduledTask -TaskName $task -TaskPath '\' -Confirm:$false
    }
    Write-Host "Tarea retirada. Se conservan las copias en $copies y la clave en $base."
    return
}

# El director prepara un solo archivo con preparar.py, fuera de Git.
$server = '@SERVER@'
$hostKey = '@HOSTKEY@'
$payload = '@PAYLOAD@'
if ($server.StartsWith('@')) { throw 'Falta preparar el instalador.' }
$openSsh = Join-Path $env:SystemRoot 'System32\OpenSSH'
foreach ($file in 'ssh.exe','ssh-keygen.exe') {
    if (-not (Test-Path -LiteralPath (Join-Path $openSsh $file) -PathType Leaf)) {
        throw 'Falta el cliente OpenSSH. Agregalo desde Caracteristicas opcionales de Windows.'
    }
}
if (-not (Test-NetConnection -ComputerName $server -Port 22 -InformationLevel Quiet)) {
    throw 'No se llega al servidor por el puerto 22. Comprueba Tailscale.'
}
foreach ($folder in $base,$copies) {
    if (-not (Test-Path -LiteralPath $folder)) {
        [void][IO.Directory]::CreateDirectory($folder)
    }
    if ((Get-Item -LiteralPath $folder -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "No se admiten carpetas redirigidas: $folder"
    }
}

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
# El directorio privado solo da acceso al usuario actual.
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true, $false)
$acl.SetOwner($identity.User)
$rule = [Security.AccessControl.FileSystemAccessRule]::new(
    $identity.User, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')
$acl.AddAccessRule($rule)
Set-Acl -LiteralPath $base -AclObject $acl
Push-Location -LiteralPath $base
try {
    if (-not (Test-Path -LiteralPath '.\id_ed25519')) {
        # PowerShell 5.1 quita las comillas del argumento vacio de los programas nativos.
        & (Join-Path $openSsh 'ssh-keygen.exe') -q -t ed25519 -N '""' -C wallo-copia -f id_ed25519
        if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear la clave.' }
    }
    $public = (Get-Content -LiteralPath '.\id_ed25519.pub' -Raw -Encoding ASCII).Trim()
    if ($public -cnotmatch '^ssh-ed25519 [A-Za-z0-9+/=]+( [^\r\n]*)?$') {
        throw 'Clave publica incorrecta.'
    }
    Set-Content -LiteralPath '.\known_hosts' -Value "$server $hostKey" -Encoding ASCII
    Set-Content -LiteralPath '.\servidor' -Value $server -Encoding ASCII
    Set-Content -LiteralPath '.\empty' -Value '' -Encoding ASCII
    $scriptPath = Join-Path $base 'recoger.ps1'
    [IO.File]::WriteAllBytes($scriptPath, [Convert]::FromBase64String($payload))
} finally {
    Pop-Location
}

$psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$arguments = '--headless "' + $psExe + '" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $scriptPath + '"'
$action = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\conhost.exe') -Argument $arguments
$hourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 1)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $identity.Name
$principal = New-ScheduledTaskPrincipal -UserId $identity.Name -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName $task -TaskPath '\' -Action $action -Trigger @($hourly,$logon) -Principal $principal -Settings $settings -Force | Out-Null
Set-Clipboard -Value $public
Write-Host 'Tarea creada. Pega con Ctrl+V la clave publica en el chat. No compartas la privada.'
