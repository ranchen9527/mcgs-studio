# Commit only plans reproducible by native_tool.strategy_add.
param(
 [Parameter(Mandatory)][string]$Project,
 [Parameter(Mandatory)][string]$Manifest,
 [string]$Backup,
 [switch]$Commit
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'ace-runtime.ps1')
. (Join-Path $PSScriptRoot 'transaction_common.ps1')
$Provider = 'auto'
$script:SelectedProvider = $null
$script:RawTables = @('System','Stgy','Trigger')
$Project = (Resolve-Path -LiteralPath $Project).Path
$Manifest = (Resolve-Path -LiteralPath $Manifest).Path
if ([IO.Path]::GetExtension($Project) -ine '.mcp') {throw 'Expected an MCP project'}
$folder = Split-Path -Parent $Manifest
$report = Join-Path $folder 'strategy-transaction.json'
if ($report -ieq $Manifest -or (Test-Path -LiteralPath $report -PathType Container)) {throw 'Invalid strategy report path'}
if ((Test-Path -LiteralPath $report) -and ((Get-Item -LiteralPath $report).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'Strategy report must be a regular file'
}
$root = Split-Path -Parent $Project
$stage = Join-Path $root ('.mcgs_strategy_' + [guid]::NewGuid().ToString('N') + '.mcp')

function Test-StrategyWrite($After) {
    foreach ($delta in (CompareMaps $before $After)) {
        if ($delta.action -eq 'field_changed' -and $updates.ContainsKey("$($delta.table)/$($delta.key)/$($delta.field)")) {continue}
        if ($delta.action -eq 'row_changed' -and $delta.table -eq 'Trigger' -and $added.ContainsKey([string]$delta.key)) {continue}
        throw "Unexpected change: $($delta.table)/$($delta.key)"
    }
    foreach ($op in $plan) {
        $row = $After[$op.table][[string]$op.key]
        if ($row[$op.field] -cne (ValueFingerprint $op.raw)) {throw 'Strategy BLOB readback mismatch'}
        if ($op.table -eq 'Trigger') {
            foreach ($field in 'iID','lStgyID','lType') {
                if ($row[$field] -cne (ValueFingerprint ([int]$op.values[$field]))) {throw "Trigger mismatch: $field"}
            }
        }
    }
}

function Invoke-StrategyWrite {
    $connection = Connection $stage 'Share Exclusive'
    $tx = $null
    try {
        $tx = $connection.BeginTransaction()
        foreach ($op in $plan) {
            $cmd = $connection.CreateCommand()
            try {
                $cmd.Transaction = $tx
                switch ($op.table) {
                    'Stgy' { $cmd.CommandText = 'UPDATE [Stgy] SET [lbObjects]=? WHERE [iStgyID]=0' }
                    'System' { $cmd.CommandText = "UPDATE [System] SET [lbContext]=? WHERE [strName]='StgyAndTrigger'" }
                    'Trigger' {
                        $cmd.CommandText = 'INSERT INTO [Trigger] ([iID],[lStgyID],[lType],[lbContext]) VALUES (?,?,?,?)'
                        foreach ($field in 'iID','lStgyID','lType') {
                            [void]$cmd.Parameters.AddWithValue($field, [int]$op.values[$field])
                        }
                    }
                    default {throw 'Unsupported strategy operation'}
                }
                $param = $cmd.Parameters.Add('payload',[Data.OleDb.OleDbType]::LongVarBinary,$op.raw.Length)
                $param.Value = $op.raw
                if ($cmd.ExecuteNonQuery() -ne 1) {throw 'Expected one row per strategy operation'}
            } finally {$cmd.Dispose()}
        }
        Test-StrategyWrite (ReadDatabase $connection $tx).fingerprints
        $tx.Commit()
    } catch {
        if ($tx) {try {$tx.Rollback()} catch {}}
        throw
    } finally {
        if ($tx) {$tx.Dispose()}
        $connection.Dispose()
    }
}

$work = [IO.Directory]::CreateTempSubdirectory('mcgs_strategy_').FullName
try {
    $base = Capture $Project $work
    $before = $base.fingerprints
    WriteJson (Join-Path $work 'index.json') @{sha256=$base.sha256;rows=$base.rows}
    WriteJson (Join-Path $work 'fingerprints.json') @{sha256=$base.sha256;fingerprints=$before}
    $hash = SharedHash $Manifest
    & (PythonPath) -B -X utf8 (Join-Path $PSScriptRoot 'validate_strategy_plan.py') $work $Manifest
    if ($LASTEXITCODE -ne 0 -or (SharedHash $Manifest) -cne $hash) {throw '策略清单未通过原生校验'}
    $verified = Join-Path $work 'verified'
    $canonical = Get-Content -LiteralPath (Join-Path $verified 'manifest.json') -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
    $updates = @{}
    $added = @{}
    $plan = foreach ($op in $canonical.operations) {
        if ($op.action -eq 'insert') {
            $field = 'lbContext'
            $added[[string]$op.key] = $true
        } else {
            $field = @($op.values.Keys)[0]
            $updates["$($op.table)/$($op.key)/$field"] = $true
        }
        @{table=$op.table;key=$op.key;field=$field;values=$op.values;raw=(ManifestBlob $op.values[$field] $verified)}
    }
    $result = [ordered]@{
        project=$Project;manifest=$Manifest;input_sha256=$base.sha256;manifest_sha256=$hash
        updates=@($updates.Keys);inserts=@($added.Keys | ForEach-Object {"Trigger/$_"})
        committed=$false;native_compile_verified=$false;backup=$null
    }
    if ($Commit) {
        $saved = Save-McgsMcpBackup $Project $base.sha256 $Backup
        $result.backup = $saved.path
        $result['backup_sha256'] = $saved.sha256
        $copy = StableCopy $Project $stage
        if ($copy.sha256 -cne $base.sha256) {throw 'Strategy project changed'}
        Invoke-StrategyWrite
        $after = Capture $stage
        Test-StrategyWrite $after.fingerprints
        if ((SharedHash $Project) -cne $base.sha256 -or (SharedHash $stage) -cne $after.sha256) {throw 'Strategy project changed'}
        [IO.File]::Replace($stage, $Project, [NullString]::Value)
        $result['sha256_after'] = SharedHash $Project
        if ($result.sha256_after -cne $after.sha256) {throw 'Published strategy project mismatch'}
        $result.committed = $true
        $result['all_written_values_reread_equal'] = $true
        $result['all_unlisted_rows_and_fields_exact'] = $true
    }
    $result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $report -Encoding utf8
    $result | ConvertTo-Json -Depth 8
} finally {
    if (Test-Path -LiteralPath $stage -PathType Leaf) {Remove-Item -LiteralPath $stage}
    if ([IO.Path]::GetDirectoryName($work) -eq [IO.Path]::TrimEndingDirectorySeparator([IO.Path]::GetTempPath()) -and
        [IO.Path]::GetFileName($work).StartsWith('mcgs_strategy_')) {
        foreach ($dir in @((Join-Path $work 'verified'), $work)) {
            if (Test-Path -LiteralPath $dir -PathType Container) {
                $item = Get-Item -LiteralPath $dir
                if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {continue}
                foreach ($file in $item.EnumerateFiles()) {Remove-Item -LiteralPath $file.FullName}
                if (-not (Get-ChildItem -LiteralPath $dir -Force)) {Remove-Item -LiteralPath $dir}
            }
        }
    }
}
