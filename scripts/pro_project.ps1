param(
 [Parameter(Mandatory,Position=0)][ValidateSet('doctor','inspect','snapshot','fingerprints','compare','apply')][string]$Command,
 [string]$Project, [string]$Out, [string]$Left, [string]$Right, [string]$Manifest,
 [string]$RecipeRoot, [string]$Report, [string]$Backup,
 [ValidateSet('auto','Microsoft.ACE.OLEDB.16.0','Microsoft.ACE.OLEDB.12.0')][string]$Provider='auto',
 [ValidateSet('database','auto','bytes')][string]$Write='auto',
 [switch]$Commit, [switch]$InPlace
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'ace-runtime.ps1')
$script:SelectedProvider=$null
$script:RawTables=@('Alarm','Data','DDEConnection','DDEConnectionPoint','Stgy','System','Trigger','WndControl','WndDevice','WndUser')
$script:KeyColumns=@{System='strName';Stgy='iStgyID';Trigger='iID';WndUser='iID';WndControl='iID'}
$script:WriteFields=@{System=@('lbContext');Stgy=@('lbObjects');Trigger=@('lbContext');WndUser=@('lbObjects');WndControl=@('lbObjects')}

. (Join-Path $PSScriptRoot 'transaction_common.ps1')
function CheckChanges($Before,$After,$Allowed,$Expected){
 $changes=CompareMaps $Before $After
 foreach($d in $changes){
  if($d.action -ne 'field_changed' -or -not $Allowed.ContainsKey($d.table+'/'+$d.key+'/'+$d.field)){throw 'Transaction changed an unlisted table, row or field.'}
 }
 foreach($id in $Expected.Keys){$v=$Expected[$id];if($After[$v.table][[string]$v.key][$v.field] -ne $v.fingerprint){throw 'A written BLOB did not read back exactly.'}}
 return ,$changes
}

try{
 if($Project -and $Command -ne 'compare' -and [IO.Path]::GetExtension($Project) -ine '.MCP'){throw 'Only native McgsPro .MCP projects are accepted.'}
 if($Report -and (Test-Path -LiteralPath (FullPath $Report))){throw 'Report path already exists; choose a new report before starting.'}
 $result=$null
 switch($Command){
  'doctor'{
   $providers=[Collections.Generic.List[string]]::new()
   $r=[Data.OleDb.OleDbEnumerator]::GetRootEnumerator();try{while($r.Read()){if([string]$r['SOURCES_NAME'] -match '^Microsoft\.ACE\.OLEDB\.(12|16)\.0$'){$providers.Add([string]$r['SOURCES_NAME'])}}}finally{$r.Dispose()}
   $python=$null
   if($env:MCGS_PYTHON){$python=$env:MCGS_PYTHON}else{$p=Get-Command python -ErrorAction SilentlyContinue;if($p){$python=$p.Source}}
   $result=[ordered]@{powershell=$PSVersionTable.PSVersion.ToString();process_bits=([IntPtr]::Size*8);ace_providers=@($providers.ToArray());python=$python;source_written=$false;database_write_tested=$false}
   if($Project){$d=Capture (FullPath $Project);$result['project_sha256']=$d.sha256;$result['tables']=@($d.tables|ForEach-Object {@{table=$_.table;rows=$_.rows}});$result['project_read_passed']=$true}
  }
  'snapshot'{
   Need $Project 'Project';Need $Out 'Out';$src=FullPath $Project;$dest=FullPath $Out
   $copy=StableCopy $src $dest;$files=[Collections.Generic.List[object]]::new()
   if($RecipeRoot){
    $root=FullPath $RecipeRoot;$recipeDest=$dest+'.recipes'
    if(Test-Path -LiteralPath $recipeDest){throw 'Recipe snapshot directory already exists.'}
    [void][IO.Directory]::CreateDirectory($recipeDest)
    $namesBefore=@(Get-ChildItem -LiteralPath $root -File -Recurse|ForEach-Object {[IO.Path]::GetRelativePath($root,$_.FullName)}|Sort-Object)
    foreach($name in $namesBefore){$files.Add((StableCopy (Join-Path $root $name) (Join-Path $recipeDest $name)))}
    $namesAfter=@(Get-ChildItem -LiteralPath $root -File -Recurse|ForEach-Object {[IO.Path]::GetRelativePath($root,$_.FullName)}|Sort-Object)
    if(($namesBefore -join "`n") -cne ($namesAfter -join "`n")){throw 'Runtime recipe membership changed during the snapshot.'}
    foreach($file in $files){if((SharedHash $file.source) -ne $file.sha256){throw 'A runtime recipe changed during the snapshot.'}}
   }
   if((SharedHash $src) -ne $copy.sha256){throw 'Project changed during recipe snapshot.'}
   $result=[ordered]@{project=$copy;runtime_recipes=@($files.ToArray());runtime_count=$files.Count;time=(Get-Date).ToString('o');source_written=$false;cross_file_transaction_snapshot=$false}
   WriteJson ($dest+'.snapshot.json') $result
  }
  'inspect'{
   Need $Project 'Project';$directory=''
   if($Out){$directory=FullPath $Out;if(Test-Path -LiteralPath $directory){throw 'Inspect output directory must be new.'};[void][IO.Directory]::CreateDirectory($directory)}
   $data=Capture (FullPath $Project) $directory
   if($directory){$index=[ordered]@{};foreach($key in $data.Keys){if($key -ne 'fingerprints'){$index[$key]=$data[$key]}};WriteJson (Join-Path $directory 'index.json') $index;$fp=[ordered]@{};foreach($key in $data.Keys){if($key -ne 'rows'){$fp[$key]=$data[$key]}};WriteJson (Join-Path $directory 'fingerprints.json') $fp}
   $result=[ordered]@{input=$data.input;sha256=$data.sha256;project_family=$data.project_family;project_version=$data.project_version;tables=@($data.tables|ForEach-Object {@{table=$_.table;rows=$_.rows}});table_count=$data.table_count;safe_export_rows=$data.rows.Count;export_directory=$directory;source_unchanged=$true;account_values_withheld=$true;native_compile_verified=$false}
  }
  'fingerprints'{
   Need $Project 'Project';$data=Capture (FullPath $Project);$data.Remove('rows')
   if($Out){WriteJson $Out $data;$result=@{sha256=$data.sha256;tables=$data.table_count;fingerprints=(FullPath $Out);source_unchanged=$true}}else{$result=$data}
  }
  'compare'{
   Need $Left 'Left';Need $Right 'Right';$a=Get-Content -LiteralPath $Left -Raw -Encoding utf8|ConvertFrom-Json -AsHashtable;$b=Get-Content -LiteralPath $Right -Raw -Encoding utf8|ConvertFrom-Json -AsHashtable
   $delta=CompareMaps $a.fingerprints $b.fingerprints;$result=[ordered]@{left_sha256=$a.sha256;right_sha256=$b.sha256;equal=($delta.Count -eq 0);changes=$delta;count=$delta.Count;source_written=$false}
  }
  'apply'{
   Need $Project 'Project';Need $Manifest 'Manifest';$src=FullPath $Project;$manifestPath=FullPath $Manifest;$manifestDirectory=[IO.Path]::GetDirectoryName($manifestPath)
   $m=Get-Content -LiteralPath $manifestPath -Raw -Encoding utf8|ConvertFrom-Json -AsHashtable
   if(-not $m.Contains('input_sha256') -or $m.input_sha256 -notmatch '^[0-9a-fA-F]{64}$'){throw 'Manifest requires input_sha256.'}
   $base=Capture $src
   $isPro=$base.project_family -eq 'Pro'
   if($base.sha256 -ne $m.input_sha256.ToLowerInvariant()){throw 'Input SHA256 differs from the manifest baseline. Rebase; do not weaken the guard.'}
   if(-not $m.Contains('operations') -or $m.operations.Count -eq 0){throw 'Empty operation list.'}
   $allowed=@{};$expected=@{};$prepared=[Collections.Generic.List[object]]::new()
   foreach($op in $m.operations){
    if($op.action -ne 'update' -or -not $script:WriteFields.ContainsKey($op.table)){throw 'Only existing-row updates in the fixed table whitelist are implemented.'}
    if($op.key_column -ne $script:KeyColumns[$op.table]){throw 'Wrong table key column.'}
    $key=[string]$op.key
    if(-not $base.fingerprints[$op.table].Contains($key)){throw 'Manifest target row does not exist.'}
    if($op.table -eq 'System' -and $key -notmatch '^(ObjData|ObjPointerRule|StgyAndTrigger|MCGS_RECIPE_.+|MCGS_PICTURE_.+|MCGSTPCSize|ProWndBGColor|TPCInfo)$'){throw 'System row is outside the editing whitelist.'}
    if($op.table -eq 'Stgy' -and $key -ne '0'){throw 'Only the proven Stgy row 0 strategy-array container is supported.'}
    if($op.values.Count -eq 0 -or $op.before.Count -ne $op.values.Count){throw 'Every written field must have one before fingerprint.'}
    foreach($field in $op.values.Keys){
     if($field -notin $script:WriteFields[$op.table] -or -not $op.before.Contains($field) -or -not $base.fingerprints[$op.table][$key].Contains($field)){throw 'Field is outside the fixed whitelist.'}
     if($op.before[$field] -ne $base.fingerprints[$op.table][$key][$field]){throw 'Field before fingerprint mismatch.'}
     $id=$op.table+'/'+$key+'/'+$field;if($allowed.ContainsKey($id)){throw 'Duplicate field write.'}
     $raw=ManifestBlob $op.values[$field] $manifestDirectory;$allowed[$id]=$true
     $expected[$id]=@{table=$op.table;key=$key;field=$field;fingerprint=(ValueFingerprint $raw)}
     $prepared.Add(@{table=$op.table;key_column=$op.key_column;key=$op.key;field=$field;raw=$raw})
    }
   }
   $pairA=$allowed.ContainsKey('Stgy/0/lbObjects');$pairB=$allowed.ContainsKey('System/StgyAndTrigger/lbContext')
   if($pairA -ne $pairB){throw 'Strategy-source changes require both native strategy containers in one transaction.'}
   if($InPlace){if($Out){throw '-InPlace and -Out are mutually exclusive.'};$target=$src}
   else{Need $Out 'Out';$target=FullPath $Out;if($target -ieq $src -or (Test-Path -LiteralPath $target)){throw 'Copy output must be a new path. For authorized in-place work use -InPlace.'}}
   $result=[ordered]@{input=$src;input_sha256=$base.sha256;target=$target;manifest_sha256=(SharedHash $manifestPath);fields=$prepared.Count;preflight_passed=$true;committed=$false;in_place=[bool]$InPlace;source_written=$false;native_compile_verified=$false;native_runtime_verified=$false;physically_tested=$false}
   if($Commit){
    if($InPlace){
     $saved=Save-McgsMcpBackup $src $base.sha256 $Backup
     $result['backup']=[ordered]@{source=$src;output=$saved.path;sha256=$saved.sha256;bytes=$saved.bytes;stable_shared_copy=$true;source_written=$false}
    }
    else{$saved=StableCopy $src $target;if($saved.sha256 -ne $base.sha256){throw 'Copied baseline changed.'}}
    if((SharedHash $src) -ne $base.sha256){throw 'Input changed after preflight.'}
    $writePath='database'
    if($Write -ne 'database'){
     # 字节级回写：BLOB 连续时文件大小与 Jet 页结构完全不变。分页则拒绝，auto 自动落回数据库。
     $directReport=Join-Path $manifestDirectory 'direct-report.json'
     if(Test-Path -LiteralPath $directReport){Remove-Item -LiteralPath $directReport -Force}
     $directScript=Join-Path $PSScriptRoot 'native/direct_apply.py'
     $directOk=$false;$directFail=$null
     try{
      $py=PythonPath
      & $py -B -X utf8 $directScript --target $target --manifest $manifestPath --report $directReport 2>&1|Out-Null
      if($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $directReport)){
       $directOk=$true;$result['direct_report']=Get-Content -LiteralPath $directReport -Raw -Encoding utf8|ConvertFrom-Json -AsHashtable
      }elseif(Test-Path -LiteralPath $directReport){
       $directFail=(Get-Content -LiteralPath $directReport -Raw -Encoding utf8|ConvertFrom-Json -AsHashtable).error
      }else{$directFail="direct_apply exit $LASTEXITCODE without report"}
     }catch{$directFail=$_.Exception.Message}
     if($directOk){$writePath='bytes'}
     elseif($Write -eq 'bytes'){throw "Direct byte write refused: $directFail. Use -Write database (or -Write auto to fall back)."}
     else{$result['direct_refused']=$directFail}
    }
    if($writePath -eq 'bytes'){
     $after=Capture $target;$delta=CheckChanges $base.fingerprints $after.fingerprints $allowed $expected
    }else{
     $conn=Connection $target 'Share Exclusive';$tx=$null
     try{
      $locked=ReadDatabase $conn
      if((CompareMaps $base.fingerprints $locked.fingerprints).Count -ne 0){throw 'Database changed before exclusive transaction.'}
      $tx=$conn.BeginTransaction()
      foreach($p in $prepared){
       $cmd=$conn.CreateCommand();$cmd.Transaction=$tx;$cmd.CommandText='UPDATE ['+$p.table+'] SET ['+$p.field+']=? WHERE ['+$p.key_column+']=?'
       try{
        $param=$cmd.Parameters.Add('value',[Data.OleDb.OleDbType]::LongVarBinary,$p.raw.Length);$param.Value=$p.raw
        $keyValue=if($p.key_column -eq 'strName'){[string]$p.key}else{[int]$p.key};[void]$cmd.Parameters.AddWithValue('rowkey',$keyValue)
        if($cmd.ExecuteNonQuery() -ne 1){throw 'An update did not affect exactly one row.'}
       }finally{$cmd.Dispose()}
      }
      $inside=ReadDatabase $conn $tx;$delta=CheckChanges $base.fingerprints $inside.fingerprints $allowed $expected
      $tx.Commit();$tx.Dispose();$tx=$null
      $after=ReadDatabase $conn;$delta=CheckChanges $base.fingerprints $after.fingerprints $allowed $expected
     }catch{if($tx){try{$tx.Rollback()}catch{}};throw}finally{if($tx){$tx.Dispose()};$conn.Dispose()}
    }
    if(-not $InPlace -and (SharedHash $src) -ne $base.sha256){throw 'Original source changed during copy build.'}
    $result['write_path']=$writePath
    $result['committed']=$true;$result['source_written']=[bool]$InPlace;$result['output_sha256']=SharedHash $target;$result['changes']=$delta
    $result['all_unlisted_fields_unchanged']=$true;$result['all_original_rows_preserved']=$true;$result['all_written_values_reread_equal']=$true
   }
  }
 }
 if($Report){WriteJson $Report $result}
 $result|ConvertTo-Json -Depth 45
}catch{
 [Console]::Error.WriteLine((@{ok=$false;command=$Command;error=$_.Exception.Message;committed_success_not_claimed=$true}|ConvertTo-Json -Compress));exit 1
}
