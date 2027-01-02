<#
.SYNOPSIS
Create a PostgreSQL backup and retain completed backups for the selected database.

.EXAMPLE
.\pg_backup.ps1 -Host localhost -DbName trademeup -User trademeup_user -Compress

.EXAMPLE
.\pg_backup.ps1 -Host localhost -DbName trademeup -UseEnvPassword -OutDir C:\backups
#>
param(
    [Alias('Host')]
    [ValidatePattern('\A[^,\r\n]+\z')]
    [string]$DbHost = "localhost",
    [ValidateRange(1, 65535)]
    [int]$Port = 5432,
    [ValidatePattern('\A[A-Za-z0-9_][A-Za-z0-9_. -]{0,62}\z')]
    [string]$DbName = "trademeup",
    [string]$User = "postgres",
    [ValidateSet('custom', 'plain')]
    [string]$Format = "custom",
    [string]$OutDir = (Join-Path (Get-Location).ProviderPath 'backups'),
    [switch]$Compress,
    [int]$RetentionDays = 30,
    [switch]$UseEnvPassword
)

$ErrorActionPreference = 'Stop'
$onWindows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
$exeSuffix = if ($onWindows) { '.exe' } else { '' }

function Write-VerifiedZip([string]$Archive, [string]$Source) {
    Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
    $entryName = [IO.Path]::GetFileName($Source)
    $zip = [IO.Compression.ZipFile]::Open($Archive, [IO.Compression.ZipArchiveMode]::Create)
    try {
        $null = [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $Source, $entryName)
    } finally {
        $zip.Dispose()
    }

    $zip = [IO.Compression.ZipFile]::OpenRead($Archive)
    try {
        $entry = $zip.GetEntry($entryName)
        if ($null -eq $entry -or $entry.Length -ne (Get-Item -LiteralPath $Source).Length) {
            throw 'The ZIP archive does not contain the complete dump.'
        }
        $stream = $entry.Open()
        try {
            if ((Get-FileHash -InputStream $stream).Hash -ne (Get-FileHash -LiteralPath $Source).Hash) {
                throw 'The ZIP archive failed verification.'
            }
        } finally {
            $stream.Dispose()
        }
    } finally {
        $zip.Dispose()
    }
}

$dumpCommand = Get-Command -Name "pg_dump$exeSuffix" -CommandType Application -ErrorAction SilentlyContinue
if ($env:PG_BIN) {
    $location = Get-Item -LiteralPath $env:PG_BIN
    $pgDump = if ($location.PSIsContainer) { Join-Path $location.FullName "pg_dump$exeSuffix" } else { $location.FullName }
} elseif ($dumpCommand) {
    $pgDump = ($dumpCommand | Select-Object -First 1).Source
} elseif ($onWindows) {
    $pgDump = 'C:\Program Files\PostgreSQL\14\bin\pg_dump.exe'
} else {
    throw 'Set PG_BIN or add PostgreSQL client tools to PATH.'
}
if (!(Test-Path -LiteralPath $pgDump -PathType Leaf)) {
    throw 'pg_dump was not found. Set PG_BIN or add PostgreSQL client tools to PATH.'
}
$pgRestore = Join-Path (Split-Path -Parent $pgDump) "pg_restore$exeSuffix"
if ($Format -eq 'custom' -and !(Test-Path -LiteralPath $pgRestore -PathType Leaf)) {
    throw 'The matching pg_restore is required to verify custom backups.'
}
if ($UseEnvPassword -and !$env:PGPASSWORD) {
    throw 'Set PGPASSWORD before using -UseEnvPassword.'
}

$outPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutDir)
$null = [IO.Directory]::CreateDirectory($outPath)
$runId = [Guid]::NewGuid().ToString('N')
$baseName = "${DbName}_backup_$(Get-Date -Format yyyyMMdd_HHmmss)_$runId"
$stageDir = Join-Path $outPath ".trademeup-partial-$runId"
$extension = if ($Format -eq 'custom') { 'dump' } else { 'sql' }
$dumpFile = Join-Path $stageDir "$baseName.$extension"
$zipFile = Join-Path $stageDir "$baseName.zip"
$null = New-Item -ItemType Directory -Path $stageDir

try {
    if ($onWindows) {
        $acl = Get-Acl -LiteralPath $stageDir
        $acl.SetAccessRuleProtection($true, $false)
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            [Security.Principal.WindowsIdentity]::GetCurrent().User,
            [Security.AccessControl.FileSystemRights]::FullControl,
            [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit',
            [Security.AccessControl.PropagationFlags]::None,
            [Security.AccessControl.AccessControlType]::Allow
        )
        $acl.SetAccessRule($rule)
        Set-Acl -LiteralPath $stageDir -AclObject $acl
    } else {
        & chmod 700 -- $stageDir
        if ($LASTEXITCODE -ne 0) { throw 'Could not restrict access to the temporary backup directory.' }
    }

    $dumpArgs = @('--host', $DbHost, '--port', $Port.ToString(), '--username', $User,
        '--format', $Format, '--file', $dumpFile, "--dbname=$DbName")
    if ($UseEnvPassword) { $dumpArgs += '--no-password' }

    $connectionEnv = @('PGHOSTADDR', 'PGSERVICE')
    if (!$UseEnvPassword) { $connectionEnv += 'PGPASSWORD' }
    $savedEnv = @{}
    foreach ($name in $connectionEnv) {
        $variable = Get-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
        if ($null -ne $variable) {
            $savedEnv[$name] = $variable.Value
            Remove-Item -LiteralPath "Env:$name"
        }
    }
    try {
        Write-Host "Saving $DbName to $outPath"
        & $pgDump @dumpArgs 2>$null
        if ($LASTEXITCODE -ne 0) { throw "pg_dump failed (exit code $LASTEXITCODE)." }
    } finally {
        foreach ($name in $savedEnv.Keys) {
            Set-Item -LiteralPath "Env:$name" -Value $savedEnv[$name]
        }
    }

    if ((Get-Item -LiteralPath $dumpFile).Length -eq 0) {
        throw 'pg_dump did not produce any backup data.'
    }
    if ($Format -eq 'custom') {
        $discard = if ($onWindows) { 'NUL' } else { '/dev/null' }
        & $pgRestore --file $discard -- $dumpFile 2>$null
        if ($LASTEXITCODE -ne 0) { throw 'The PostgreSQL archive could not be read in full.' }
    }
    $completed = $dumpFile
    if ($Compress) {
        Write-VerifiedZip $zipFile $dumpFile
        $completed = $zipFile
    }
    if ($onWindows) {
        $fileAcl = Get-Acl -LiteralPath $completed
        $fileAcl.SetAccessRuleProtection($true, $true)
        Set-Acl -LiteralPath $completed -AclObject $fileAcl
    } else {
        & chmod 600 -- $completed
        if ($LASTEXITCODE -ne 0) { throw 'Could not restrict access to the backup.' }
    }
    $destination = Join-Path $outPath ([IO.Path]::GetFileName($completed))
    [IO.File]::Move($completed, $destination)
} finally {
    [IO.File]::Delete($dumpFile)
    [IO.File]::Delete($zipFile)
    [IO.Directory]::Delete($stageDir)
}

if ($RetentionDays -gt 0) {
    $cutoff = [DateTime]::UtcNow.AddDays(-$RetentionDays)
    $namePattern = '\A' + [regex]::Escape($DbName) + '_backup_[0-9]{8}_[0-9]{6}(?:_[0-9a-f]{32})?\.(dump|sql|zip)\z'
    Get-ChildItem -LiteralPath $outPath -File | Where-Object {
        $_.Name -cmatch $namePattern -and $_.LastWriteTimeUtc -lt $cutoff -and
            -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint)
    } | ForEach-Object { Remove-Item -LiteralPath $_.FullName }
}
Write-Host "Backup completed. File saved to $destination"
