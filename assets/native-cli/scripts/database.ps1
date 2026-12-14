# 工程库读写端：从标准输入接收一条 JSON 请求，处理完毕后向标准输出回一条 JSON。
# 支持的动作：doctor（自检）、create（新建空库并灌入种子）、read（整库导出）、write（按行精确更新）。
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

. (Join-Path $PSScriptRoot '../../../scripts/ace-runtime.ps1')

[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)

$script:AceProvider = @('Microsoft.ACE.OLEDB.16.0', 'Microsoft.ACE.OLEDB.12.0') |
    Where-Object { $_ -in (Get-McgsAceProviders) } |
    Select-Object -First 1
if (-not $script:AceProvider) { throw '需要与当前进程位数一致的 ACE 16.0 或 12.0 提供程序' }

$script:Request = [Console]::In.ReadToEnd() | ConvertFrom-Json

# 标识符只允许字母开头的 ASCII 名称，统一加方括号引用
function Quote-Name([string] $name) {
    if ($name -notmatch '^[A-Za-z][A-Za-z0-9_]*$') { throw "不支持的标识符：$name" }
    return '[' + $name + ']'
}

function Connect-Store([string] $file, [bool] $readOnly) {
    $mode = if ($readOnly) { 'Read' } else { 'Share Exclusive' }
    $conn = Open-McgsAceConnection $file $mode
    $script:AceProvider = $conn.Provider
    return ,$conn
}

# 整库导出：逐表取字段定义、行数据、索引定义
function Read-Store($conn) {
    $snapshot = [ordered]@{}
    $tableSchema = $conn.GetSchema('Tables')
    $indexSchema = $conn.GetSchema('Indexes')

    $names = $tableSchema.Rows |
        Where-Object TABLE_TYPE -eq 'TABLE' |
        Sort-Object TABLE_NAME

    foreach ($entry in $names) {
        $tableName = [string]$entry.TABLE_NAME

        $cmd = $conn.CreateCommand()
        $cmd.CommandText = 'SELECT * FROM ' + (Quote-Name $tableName)
        $reader = $cmd.ExecuteReader([Data.CommandBehavior]::KeyInfo)
        $schema = $reader.GetSchemaTable()

        $fields = @()
        foreach ($col in $schema.Rows) {
            $fields += @{
                name           = [string]$col.ColumnName
                type           = [int]$col.ProviderType
                size           = [int]$col.ColumnSize
                auto_increment = [bool]$col.IsAutoIncrement
            }
        }

        $rows = @()
        while ($reader.Read()) {
            $row = [ordered]@{}
            for ($i = 0; $i -lt $reader.FieldCount; $i++) {
                $cell = $reader.GetValue($i)
                if ($cell -is [DBNull]) { $cell = $null }
                elseif ($cell -is [byte[]]) { $cell = @{ binary = [Convert]::ToBase64String($cell) } }
                $row[$reader.GetName($i)] = $cell
            }
            $rows += ,$row
        }
        $reader.Close()
        $cmd.Dispose()

        $indexes = @()
        $mine = @($indexSchema.Rows | Where-Object TABLE_NAME -eq $tableName |
                  Group-Object INDEX_NAME | Sort-Object Name)
        foreach ($group in $mine) {
            $parts = @($group.Group | Sort-Object ORDINAL_POSITION)
            $indexes += @{
                name    = [string]$group.Name
                primary = [bool]$parts[0].PRIMARY_KEY
                unique  = [bool]$parts[0].UNIQUE
                columns = @($parts | ForEach-Object { [string]$_.COLUMN_NAME })
            }
        }

        $snapshot[$tableName] = @{ fields = $fields; rows = $rows; indexes = $indexes }
    }
    return $snapshot
}

# 按字段类型把值装进参数；类型号沿用 OLE DB 的 ProviderType 数值
function Set-Parameter($cmd, $field, $value) {
    if ($null -eq $value) {
        $payload = [DBNull]::Value; $width = 1
    }
    elseif ($field.type -eq 205) {
        $payload = [Convert]::FromBase64String($value.binary); $width = [Math]::Max(1, $payload.Length)
    }
    elseif ($field.type -eq 202 -or $field.type -eq 203) {
        $payload = [string]$value; $width = [Math]::Max(1, $payload.Length)
    }
    elseif ($field.type -eq 11) {
        $payload = [bool]$value; $width = 1
    }
    elseif ($field.type -eq 4) {
        $payload = [single]$value; $width = 4
    }
    elseif ($field.type -eq 3) {
        $payload = [int]$value; $width = 4
    }
    else {
        throw "字段类型不受支持：$($field.type)"
    }

    $parameter = $cmd.Parameters.Add('p' + $cmd.Parameters.Count,
        [Data.OleDb.OleDbType][int]$field.type, $width)
    $parameter.Value = $payload
}

function Add-Row($conn, [string] $table, $fields, $row, $tx) {
    $cmd = $conn.CreateCommand()
    $cmd.Transaction = $tx
    $names = @()
    $marks = @()
    foreach ($field in $fields) {
        $names += Quote-Name $field.name
        $marks += '?'
        Set-Parameter $cmd $field $row.($field.name)
    }
    $cmd.CommandText = 'INSERT INTO ' + (Quote-Name $table) +
        ' (' + ($names -join ',') + ') VALUES (' + ($marks -join ',') + ')'
    if ($cmd.ExecuteNonQuery() -ne 1) { throw '插入语句必须恰好影响一行' }
    $cmd.Dispose()
}

# ---------------------------------------------------------------- 动作分派

$action = [string]$script:Request.action

if ($action -eq 'doctor') {
    # 建一次 ADOX 目录对象与连接对象，确认 COM 与提供程序在当前进程可用
    $probeCatalog = New-Object -ComObject ADOX.Catalog
    $probeConnection = New-Object Data.OleDb.OleDbConnection
    @{
        ado_available = $true
        process_bits  = ([IntPtr]::Size * 8)
        powershell    = $PSVersionTable.PSVersion.ToString()
        provider      = $script:AceProvider
    } | ConvertTo-Json -Compress
    exit 0
}

if ($action -eq 'create') {
    if (Test-Path -LiteralPath $script:Request.path) { throw '目标文件已存在' }

    $catalog = New-Object -ComObject ADOX.Catalog
    $connectText = New-McgsAceConnectionString $script:Request.path '' $script:AceProvider -Create
    $catalog.Create($connectText) | Out-Null
    $catalog.ActiveConnection.Close()

    $conn = Connect-Store $script:Request.path $false
    try {
        foreach ($table in $script:Request.seed.PSObject.Properties) {
            $declarations = @()
            foreach ($field in $table.Value.fields) {
                switch ([int]$field.type) {
                    3 { $sqlType = 'LONG' }
                    4 { $sqlType = 'SINGLE' }
                    11 { $sqlType = 'YESNO' }
                    202 { $sqlType = 'TEXT(' + [Math]::Min(255, [int]$field.size) + ')' }
                    203 { $sqlType = 'MEMO' }
                    205 { $sqlType = 'LONGBINARY' }
                    default { throw '表结构里出现不受支持的字段类型' }
                }
                if ($field.auto_increment) {
                    if ([int]$field.type -ne 3) { throw '自增列必须是整型' }
                    $sqlType = 'COUNTER'
                }
                $declarations += (Quote-Name $field.name) + ' ' + $sqlType
            }

            $cmd = $conn.CreateCommand()
            $cmd.CommandText = 'CREATE TABLE ' + (Quote-Name $table.Name) +
                ' (' + ($declarations -join ',') + ')'
            $cmd.ExecuteNonQuery() | Out-Null
            $cmd.Dispose()

            foreach ($index in @($table.Value.indexes)) {
                if ($null -eq $index) { continue }
                if (-not @($index.columns).Count) { throw '索引必须至少包含一列' }
                foreach ($column in $index.columns) {
                    if ($column -notin @($table.Value.fields.name)) { throw "索引引用了不存在的列：$column" }
                }
                $prefix = if ($index.unique -or $index.primary) { 'UNIQUE ' } else { '' }
                $cols = (@($index.columns | ForEach-Object { Quote-Name $_ })) -join ','
                $sql = 'CREATE ' + $prefix + 'INDEX ' + (Quote-Name $index.name) +
                    ' ON ' + (Quote-Name $table.Name) + ' (' + $cols + ')'
                if ($index.primary) { $sql += ' WITH PRIMARY' }
                $cmd = $conn.CreateCommand()
                $cmd.CommandText = $sql
                $cmd.ExecuteNonQuery() | Out-Null
                $cmd.Dispose()
            }
        }

        $tx = $conn.BeginTransaction()
        try {
            foreach ($table in $script:Request.seed.PSObject.Properties) {
                foreach ($row in $table.Value.rows) {
                    Add-Row $conn $table.Name $table.Value.fields $row $tx
                }
            }
            $tx.Commit()
        }
        catch { $tx.Rollback(); throw }
    }
    finally { $conn.Close() }

    @{ status = 'created' } | ConvertTo-Json -Compress
    exit 0
}

if ($action -notin @('read', 'write')) { throw "不支持的动作：$action" }

$conn = Connect-Store $script:Request.path ($action -eq 'read')
try {
    if ($action -eq 'read') {
        Read-Store $conn | ConvertTo-Json -Depth 40 -Compress
    }
    else {
        $current = Read-Store $conn
        $tx = $conn.BeginTransaction()
        try {
            foreach ($change in $script:Request.changes) {
                $table = [string]$change.table
                if (-not $current.Contains($table)) { throw "未知的数据表：$table" }
                $fields = @($current[$table].fields)
                if ($change.action -eq 'insert' -and $table -eq 'WndUser') {
                    Add-Row $conn $table $fields $change.values $tx
                    continue
                }
                if ($change.action -ne 'update' -or $table -notin @('System', 'WndControl', 'WndUser')) {
                    throw '操作不在工程写入范围内'
                }
                if ($change.key -ne 'iID' -or $change.values.PSObject.Properties.Name -contains 'iID') {
                    throw '必须按 iID 定位，且不能更新标识列'
                }
                if ($table -eq 'System') {
                    $row = @($current[$table].rows | Where-Object iID -eq $change.id)
                    if ($row.Count -ne 1 -or $row[0].strName -ne 'ObjData' -or
                        @($change.values.PSObject.Properties.Name | Where-Object { $_ -ne 'lbContext' }).Count) {
                        throw '兼容命令只允许更新系统变量归档'
                    }
                }
                $cmd = $conn.CreateCommand()
                $cmd.Transaction = $tx
                $assignments = @()
                foreach ($prop in $change.values.PSObject.Properties) {
                    $hit = @($fields | Where-Object name -eq $prop.Name)
                    if ($hit.Count -ne 1) { throw "要写入的列不存在：$($prop.Name)" }
                    $assignments += (Quote-Name $prop.Name) + '=?'
                    Set-Parameter $cmd $hit[0] $prop.Value
                }
                if ($assignments.Count -eq 0) { throw '更新内容为空' }

                $keyField = @($fields | Where-Object name -eq $change.key)
                if ($keyField.Count -ne 1 -or $keyField[0].type -ne 3) { throw '定位列必须是整型主键' }
                Set-Parameter $cmd $keyField[0] $change.id

                $cmd.CommandText = 'UPDATE ' + (Quote-Name $table) +
                    ' SET ' + ($assignments -join ',') +
                    ' WHERE ' + (Quote-Name $change.key) + '=?'
                if ($cmd.ExecuteNonQuery() -ne 1) { throw '更新语句必须恰好影响一行' }
                $cmd.Dispose()
            }
            $tx.Commit()
        }
        catch { $tx.Rollback(); throw }

        @{ status = 'written' } | ConvertTo-Json -Compress
    }
}
finally { $conn.Close() }
