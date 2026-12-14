param(
 [Parameter(Mandatory)][string]$输入快照,
 [Parameter(Mandatory)][string]$事务清单,
 [Parameter(Mandatory)][string]$预期清单哈希,
 [Parameter(Mandatory)][string]$输出工程,
 [Parameter(Mandatory)][string]$报告路径,
 [string]$保护文件='',
 [switch]$Commit
)
# 新增窗口受限事务：在 run.ps1 apply 的更新白名单之外，只多允许“新增 WndUser 行”（六列齐全、窗口号和窗口名都不重复）。
# 不删行、不改旧行标量。只写到一个新文件；事务内与提交后都做全表比对。不带 -Commit 时只做预检，不复制、不写。
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
if($PSVersionTable.PSVersion.Major -lt 7){throw '必须使用 PowerShell 7。'}
. (Join-Path $PSScriptRoot 'ace-runtime.ps1')
$Provider='auto';$script:SelectedProvider=$null
$script:RawTables=@('Alarm','Data','DDEConnection','DDEConnectionPoint','Stgy','System','Trigger','WndControl','WndDevice','WndUser')
. (Join-Path $PSScriptRoot 'transaction_common.ps1')
$新增列=@('iID','strName','strNote','lbObjects','iDeleteFlag','iCompileFlag')
$输入快照=FullPath $输入快照;$事务清单=FullPath $事务清单;$输出工程=FullPath $输出工程;$报告路径=FullPath $报告路径
if([IO.Path]::GetExtension($输入快照) -ine '.mcp' -or [IO.Path]::GetExtension($输出工程) -ine '.mcp'){throw '输入和输出都必须是 McgsPro .mcp。'}
if($报告路径 -ieq $输出工程){throw "报告与工程路径不能相同"}
if($输出工程 -ieq $输入快照){throw '输出必须是新文件，不能就地改。'}
if((Test-Path -LiteralPath $输出工程) -or (Test-Path -LiteralPath $报告路径)){throw '输出或报告已存在，禁止覆盖。'}
if((SharedHash $事务清单) -cne $预期清单哈希.ToLowerInvariant()){throw '事务清单哈希不符。'}
$保护=@($保护文件 -split ';' | Where-Object {$_} | ForEach-Object {FullPath $_})
$保护前=@{};foreach($f in $保护){$保护前[$f]=SharedHash $f}
$清单=Get-Content -LiteralPath $事务清单 -Raw -Encoding utf8|ConvertFrom-Json -AsHashtable
$清单目录=[IO.Path]::GetDirectoryName($事务清单)
$基线=Capture $输入快照
if($基线.sha256 -cne ([string]$清单.input_sha256).ToLowerInvariant()){throw '输入快照与清单基线不符。底稿变了就重新导出、重新生成清单，不要放宽校验。'}
$前=$基线.fingerprints
if(-not $清单.Contains('operations') -or $清单.operations.Count -eq 0){throw '清单没有操作。'}
$已有窗口名=@{};foreach($k in $前.WndUser.Keys){$已有窗口名[$前.WndUser[$k].strName]=$k}
$新增=@{};$新增名=@{};$准备=[Collections.Generic.List[object]]::new()
foreach($op in $清单.operations){
 $表=[string]$op.table;$键=[string]$op.key
 if($op.action -cne 'insert' -or $op.key_column -cne 'iID'){throw '仅允许按 iID 新增窗口'}
  if($表 -cne 'WndUser'){throw "只允许新增 WndUser 行：$表/$键"}
  if($前.WndUser.Contains($键) -or $新增.Contains($键)){throw "窗口号已存在：$键"}
  if((@($op.values.Keys|Sort-Object) -join ',') -cne (@($新增列|Sort-Object) -join ',')){throw "新增列不齐：$键"}
  if([int]$op.values.iID -ne [int]$键 -or [int]$op.values.iDeleteFlag -ne 0 -or [int]$op.values.iCompileFlag -ne 0){throw "新增行 ID/flag 不符：$键"}
  $名=[string]$op.values.strName
  if([string]::IsNullOrWhiteSpace($名)){throw "新增窗口没有名称：$键"}
  $名指纹=ValueFingerprint $名
  if($已有窗口名.ContainsKey($名指纹) -or $新增名.ContainsKey($名指纹)){throw "窗口名已存在：$名"}
  $新增名[$名指纹]=$true
  $值=[ordered]@{iID=[int]$op.values.iID;strName=$名;strNote=[string]$op.values.strNote;
   lbObjects=(ManifestBlob $op.values.lbObjects $清单目录);iDeleteFlag=[int]0;iCompileFlag=[int]0}
  $新增[$键]=[ordered]@{};foreach($列 in $新增列){$新增[$键][$列]=ValueFingerprint $值[$列]}
  $准备.Add(@{action='insert';table=$表;key=$键;values=$值})
}
& (PythonPath) -B -X utf8 (Join-Path $PSScriptRoot 'native/window_add.py') $事务清单 $预期清单哈希
if($LASTEXITCODE -ne 0){throw '窗口记录与清单不一致'}
function 核对($后){
 $变化=CompareMaps $前 $后
 foreach($d in $变化){
  if($d.action -eq 'row_changed' -and $d.table -eq 'WndUser' -and $新增.Contains([string]$d.key) -and -not $前.WndUser.Contains([string]$d.key)){continue}
  throw "出现未批准的变化：$($d.table)/$($d.key)/$(if($d.Contains('field')){$d.field})/$($d.action)"
 }
 foreach($k in $新增.Keys){
  if(-not $后.WndUser.Contains($k)){throw "新增行未写入：WndUser/$k"}
  if((@($后.WndUser[$k].Keys|Sort-Object) -join ',') -cne (@($新增列|Sort-Object) -join ',')){throw "新增行列集不符：$k"}
  foreach($列 in $新增列){if($后.WndUser[$k][$列] -cne $新增[$k][$列]){throw "新增行复读不符：WndUser/$k/$列"}}
 }
 if($后.WndUser.Count -ne $前.WndUser.Count+$新增.Count){throw '窗口行数不符。'}
 return ,$变化
}
$结果=[ordered]@{input=$输入快照;input_sha256=$基线.sha256;output=$输出工程;manifest_sha256=$预期清单哈希.ToLowerInvariant();
 updated_fields=@();inserted_rows=@($新增.Keys|Sort-Object|ForEach-Object {"WndUser/$_"});preflight_passed=$true;committed=$false;
 gui=$false;vendor_code_executed=$false;native_compile_verified=$false}
if(-not $Commit){
 [IO.File]::WriteAllText($报告路径,($结果|ConvertTo-Json -Depth 20),[Text.UTF8Encoding]::new($false))
 $结果|ConvertTo-Json -Depth 5;exit 0
}
$复制=StableCopy $输入快照 $输出工程
if($复制.sha256 -cne $基线.sha256){throw '复制后的新文件不是底稿。'}
$连接=Connection $输出工程 'Share Exclusive';$事务=$null
try{
 if((CompareMaps $前 (ReadDatabase $连接).fingerprints).Count -ne 0){throw '新文件与底稿不一致。'}
 $事务=$连接.BeginTransaction()
 foreach($p in $准备){
  $命令=$连接.CreateCommand();$命令.Transaction=$事务
  try{
    $命令.CommandText='INSERT INTO [WndUser] (['+($新增列 -join '],[')+']) VALUES ('+(($新增列|ForEach-Object {'?'}) -join ',')+')'
    foreach($列 in $新增列){
     $v=$p.values[$列]
     if($v -is [byte[]]){$参数=$命令.Parameters.Add($列,[Data.OleDb.OleDbType]::LongVarBinary,$v.Length);$参数.Value=$v}
     elseif($v -is [int]){$参数=$命令.Parameters.Add($列,[Data.OleDb.OleDbType]::Integer);$参数.Value=$v}
     else{$参数=$命令.Parameters.Add($列,[Data.OleDb.OleDbType]::VarWChar,[Math]::Max(1,$v.Length));$参数.Value=$v}
    }
   if($命令.ExecuteNonQuery() -ne 1){throw "操作未精确影响一行：$($p.table)/$($p.key)"}
  }finally{$命令.Dispose()}
 }
 [void](核对 (ReadDatabase $连接 $事务).fingerprints)
 $事务.Commit();$事务.Dispose();$事务=$null
}catch{if($事务){try{$事务.Rollback()}catch{}};throw}
finally{if($事务){$事务.Dispose()};$连接.Dispose()}
$复读=Capture $输出工程
$变化=核对 $复读.fingerprints
if((SharedHash $输入快照) -cne $基线.sha256){throw '输入快照发生变化。'}
foreach($f in $保护){if((SharedHash $f) -cne $保护前[$f]){throw "受保护文件发生变化：$f"}}
$结果.committed=$true;$结果['output_sha256']=$复读.sha256;$结果['windows_before']=$前.WndUser.Count;$结果['windows_after']=$复读.fingerprints.WndUser.Count
$结果['all_unlisted_rows_and_fields_exact']=$true;$结果['all_written_values_reread_equal']=$true;$结果['protected_files_unchanged']=$保护.Count;$结果['changes']=$变化
[IO.File]::WriteAllText($报告路径,($结果|ConvertTo-Json -Depth 20),[Text.UTF8Encoding]::new($false))
[pscustomobject]$结果|Select-Object output_sha256,updated_fields,inserted_rows,windows_before,windows_after,all_unlisted_rows_and_fields_exact,all_written_values_reread_equal,protected_files_unchanged|ConvertTo-Json
