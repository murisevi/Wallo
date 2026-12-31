#requires -Version 5.1
$ErrorActionPreference = 'Stop'
function Get-WalloHash([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Test-WalloZip([string]$Path) {
    $archive = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        if ($archive.Entries.Count -ne 5) { throw 'ZIP incompleto' }
        $reader = [IO.StreamReader]::new($archive.GetEntry('manifiesto.json').Open())
        try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
        foreach ($name in 'restaurar.dump','wallo.sqlite','movimientos.csv','LEEME.txt') {
            $inputStream = $archive.GetEntry($name).Open()
            try { $hash = (Get-FileHash -InputStream $inputStream -Algorithm SHA256).Hash }
            finally { $inputStream.Dispose() }
            if ($hash -ne $manifest.sha256.$name) { throw 'Contenido incorrecto' }
        }
    } finally { $archive.Dispose() }
}

function Get-WalloFiles {
    Get-ChildItem -LiteralPath $folder -File | Where-Object {
        $_.Name -cmatch ('^' + $pattern + '$') -and -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint)
    } | Sort-Object Name -Descending
}

function Get-WalloLatest([string]$Digest) {
    $line = & $sshExe @options $destination ultima $Digest
    if (($LASTEXITCODE -eq 3) -and ($Digest -ne '-')) {
        # La copia local puede ser anterior a las siete que conserva el servidor.
        $line = & $sshExe @options $destination ultima '-'
    }
    if (($LASTEXITCODE -ne 0) -or ($line -isnot [string]) -or
        ($line -cnotmatch ('^(' + $pattern + ') ([0-9a-f]{64})$'))) {
        throw 'No se pudo consultar la ultima copia.'
    }
    return $line
}

function Remove-WalloSurplus {
    # Calcular la lista completa antes de borrar. Solo cuentan ZIP validos.
    $valid = @(foreach ($file in @(Get-WalloFiles)) {
        try { Test-WalloZip $file.FullName } catch { continue }
        $file
    })
    $first = @{}
    foreach ($file in $valid) { $first[$file.Name.Substring(6,6)] = $file.Name }
    foreach ($file in ($valid | Select-Object -Skip 30)) {
        if ($first[$file.Name.Substring(6,6)] -ne $file.Name) {
            Remove-Item -LiteralPath $file.FullName
        }
    }
}

function Receive-WalloCopy {
    $digest = '-'
    foreach ($file in @(Get-WalloFiles)) {
        try {
            Test-WalloZip $file.FullName
            $digest = Get-WalloHash $file.FullName
            break
        } catch { continue }
    }
    $latest = Get-WalloLatest $digest
    $name, $expected = $latest.Split(' ')
    if ($expected -eq $digest) { return }
    $final = Join-Path $folder $name
    if ((Test-Path -LiteralPath $final -PathType Leaf) -and ((Get-WalloHash $final) -eq $expected)) {
        Test-WalloZip $final
        [void](Get-WalloLatest $expected)
        return
    }
    $partial = Join-Path $folder 'wallo.zip.parcial'
    if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial }

    # Solo rutas relativas fijas, IPv4 validada y nombre limitado por la expresion
    # anterior. cmd conserva los bytes que la redireccion de PowerShell 5.1 altera.
    $command = '%SystemRoot%\System32\OpenSSH\ssh.exe ' + ($options -join ' ') +
        " $destination dame $name > WalloCopias\wallo.zip.parcial"
    & "$env:SystemRoot\System32\cmd.exe" /d /c $command
    if (($LASTEXITCODE -ne 0) -or ((Get-WalloHash $partial) -ne $expected)) {
        throw 'Descarga incompleta o huella incorrecta.'
    }
    Test-WalloZip $partial
    if (Test-Path -LiteralPath $final) {
        # Incluso si la copia anterior esta danada, conservarla aparte.
        [IO.File]::Move($final, ($final + '.' + [guid]::NewGuid().ToString() + '.anterior'))
    }
    [IO.File]::Move($partial, $final)
    Remove-WalloSurplus
    # Si falla, la consulta de la proxima hora vuelve a enviar la misma huella.
    [void](Get-WalloLatest $expected)
}

$resultPath = Join-Path $PSScriptRoot 'resultado.txt'
try {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $folder = Join-Path $env:USERPROFILE 'WalloCopias'
    $sshExe = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh.exe'
    $pattern = 'wallo-[0-9]{8}-[0-9]{6}\.zip'

    Push-Location -LiteralPath $env:USERPROFILE
    try {
        $server = (Get-Content -LiteralPath '.\.wallo-ssh\servidor' -Raw -Encoding ASCII).Trim()
        if ($server -cnotmatch '^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}$') {
            throw 'Servidor incorrecto.'
        }
        $destination = "wallo-copia@$server"
        $options = @('-F','.wallo-ssh/empty','-i','.wallo-ssh/id_ed25519',
            '-o','UserKnownHostsFile=.wallo-ssh/known_hosts','-o','GlobalKnownHostsFile=.wallo-ssh/empty',
            '-o','StrictHostKeyChecking=yes','-o','IdentitiesOnly=yes','-o','BatchMode=yes',
            '-o','ConnectTimeout=10','-o','ServerAliveInterval=5','-o','ServerAliveCountMax=3')
        $lock = [IO.File]::Open((Join-Path $PSScriptRoot 'recogida.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
        try { Receive-WalloCopy } finally { $lock.Dispose() }
    } finally { Pop-Location }
    Set-Content -LiteralPath $resultPath -Encoding UTF8 -Value "$(Get-Date -Format o) OK - copia comprobada"
} catch {
    Set-Content -LiteralPath $resultPath -Encoding UTF8 -Value "$(Get-Date -Format o) ERROR - $($_.Exception.Message)"
    throw
}
