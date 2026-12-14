function FullPath([string]$Path){return [IO.Path]::GetFullPath($Path)}
function Need([string]$Value,[string]$Name){if([string]::IsNullOrWhiteSpace($Value)){throw "Missing -$Name"}}
function Sha([byte[]]$Bytes){return [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Bytes)).ToLowerInvariant()}
function SharedHash([string]$Path){
 $s=[IO.File]::Open($Path,'Open','Read',([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
 try{return [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($s)).ToLowerInvariant()}finally{$s.Dispose()}
}
function ValueFingerprint($Value){
 if($null -eq $Value -or $Value -is [DBNull]){return 'null'}
 if($Value -is [byte[]]){return 'binary:'+$Value.Length+':'+(Sha $Value)}
 $v=$Value.GetType().FullName+':'+[Convert]::ToString($Value,[Globalization.CultureInfo]::InvariantCulture)
 return Sha ([Text.Encoding]::UTF8.GetBytes($v))
}
function SensitiveTable([string]$Table){return $Table -notin $script:RawTables}
function SafeSystemRow([string]$Key){
 # Account, connection and access-control objects remain fingerprint-only.
 return $Key -match '^(ObjData|ObjPointerRule|StgyAndTrigger|MCGS_RECIPE_.+|MCGSVER|MCGSTPCSize|ProWndBGColor|MCGS_PICTURE_.+|VARCOLLECTTABLE|VARCOLLECTTABLEWND|TPCInfo)$'
}
function SafeKey([string]$Table,[string]$Key){
 if(SensitiveTable $Table){return 'rowkey_sha256:'+(Sha ([Text.Encoding]::UTF8.GetBytes($Key)))}
 return $Key
}
function WriteJson([string]$Path,$Data){
 $p=FullPath $Path
 if(Test-Path -LiteralPath $p){throw "Refusing to overwrite report: $p"}
 $parent=[IO.Path]::GetDirectoryName($p)
 if(-not (Test-Path -LiteralPath $parent -PathType Container)){[void][IO.Directory]::CreateDirectory($parent)}
 [IO.File]::WriteAllText($p,($Data|ConvertTo-Json -Depth 45),[Text.UTF8Encoding]::new($false))
}
function Connection([string]$Path,[string]$Mode='Read'){
 $requested=if($script:SelectedProvider){$script:SelectedProvider}else{$Provider}
 $c=Open-McgsAceConnection $Path $Mode $requested
 $script:SelectedProvider=$c.Provider
 return ,$c
}
function ReadDatabase($Conn,$Transaction=$null,[string]$ExportDirectory=''){
 $tables=[ordered]@{};$schemas=[Collections.Generic.List[object]]::new();$exports=[Collections.Generic.List[object]]::new()
 foreach($table in @($Conn.GetSchema('Tables')|Where-Object TABLE_TYPE -eq 'TABLE'|Select-Object -ExpandProperty TABLE_NAME|Sort-Object)){
  if($table -notmatch '^[A-Za-z0-9_]+$'){throw 'Unexpected database table identifier; refusing to interpolate it.'}
  $cmd=$Conn.CreateCommand();$cmd.CommandText='SELECT * FROM ['+$table+']';if($Transaction){$cmd.Transaction=$Transaction}
  $reader=$cmd.ExecuteReader();$rows=@{};$count=0
  try{
   $columns=@(for($i=0;$i -lt $reader.FieldCount;$i++){[ordered]@{name=$reader.GetName($i);type=$reader.GetDataTypeName($i)}})
   while($reader.Read()){
    $count++;$rawKey=if($table -eq 'System'){[string]$reader['strName']}else{[string]$reader.GetValue(0)}
    $key=SafeKey $table $rawKey
    if($rows.ContainsKey($key)){throw "Duplicate row key in $table"}
    $fp=[ordered]@{};$export=[ordered]@{table=$table;row_key=$key}
    $rawAllowed=(-not (SensitiveTable $table)) -and ($table -ne 'System' -or (SafeSystemRow $rawKey))
    for($i=0;$i -lt $reader.FieldCount;$i++){
     $name=$reader.GetName($i);$v=$reader.GetValue($i);$fp[$name]=ValueFingerprint $v
     if($ExportDirectory -and $rawAllowed){
      if($v -is [DBNull]){$export[$name]=$null}
      elseif($v -is [byte[]]){
       $file=$table+'_'+(Sha ([Text.Encoding]::UTF8.GetBytes($rawKey))).Substring(0,16)+'_'+$name+'.bin'
       [IO.File]::WriteAllBytes((Join-Path $ExportDirectory $file),$v)
       $export[$name]=[ordered]@{file=$file;bytes=$v.Length;sha256=(Sha $v)}
      }else{$export[$name]=$v}
     }
    }
    $rows[$key]=$fp
    if($ExportDirectory -and $rawAllowed){$exports.Add($export)}
   }
   $schemas.Add([ordered]@{table=$table;rows=$count;columns=$columns;account_values_withheld=(SensitiveTable $table)})
  }finally{$reader.Dispose();$cmd.Dispose()}
  $tables[$table]=$rows
 }
 return [ordered]@{tables=@($schemas.ToArray());fingerprints=$tables;rows=@($exports.ToArray())}
}
function Capture([string]$Path,[string]$ExportDirectory=''){
 $before=SharedHash $Path;$conn=Connection $Path
 try{
  $data=ReadDatabase $conn $null $ExportDirectory
  $versionCommand=$conn.CreateCommand();$versionCommand.CommandText="SELECT [lbContext] FROM [System] WHERE [strName]='MCGSVER'"
  try{$versionValue=$versionCommand.ExecuteScalar();$version=if($versionValue -is [byte[]]){[Text.Encoding]::Unicode.GetString($versionValue).TrimEnd([char]0)}else{''}}finally{$versionCommand.Dispose()}
  $data['project_version']=$version
  # 版本标签识别：取三段版本号，供分版本路由，避免改错
  $data['project_version_tag']=if($version -match 'McgsPro (\d+)\.(\d+)\.(\d+)'){"$($matches[1]).$($matches[2]).$($matches[3])"}else{'unknown'}
  # 图片格式探测：System 表是否存在 MCGS_PICTURE_DATA_* 图库行；有则 library，无则 embedded
  $data['picture_format']=if(@($data.fingerprints.System.Keys | Where-Object {$_ -like 'MCGS_PICTURE_DATA_*'}).Count -gt 0){'library'}else{'embedded'}
  $data['project_family']=if($version -like 'McgsPro *'){'Pro'}elseif($version -like 'McgsStu *'){'Stu'}else{'unrecognized'}
  if($data.project_family -ne 'Pro'){throw "This skill supports McgsPro projects only; got family '$($data.project_family)' (McgsStu is out of scope)."}
 }finally{$conn.Dispose()}
 if((SharedHash $Path) -ne $before){throw 'Project changed while reading. Re-snapshot and rebase instead of using this result.'}
 $data['input']=$Path;$data['sha256']=$before;$data['table_count']=$data.tables.Count
 $data['source_unchanged']=$true;$data['provider']=$script:SelectedProvider;$data['mode']='ACE Mode=Read'
 $data['all_field_values_fingerprinted']=$true;$data['account_values_withheld']=$true
 $data['native_compile_verified']=$false;$data['native_runtime_verified']=$false;$data['physically_tested']=$false
 return $data
}
function StableCopy([string]$Source,[string]$Destination){
 if(Test-Path -LiteralPath $Destination){throw "Destination already exists: $Destination"}
 $item=Get-Item -LiteralPath $Source;$size=$item.Length;$mtime=$item.LastWriteTimeUtc;$before=SharedHash $Source
 $parent=[IO.Path]::GetDirectoryName($Destination);[void][IO.Directory]::CreateDirectory($parent)
 $src=[IO.File]::Open($Source,'Open','Read',([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
 try{$dst=[IO.File]::Open($Destination,'CreateNew','Write',[IO.FileShare]::None);try{$src.CopyTo($dst)}finally{$dst.Dispose()}}finally{$src.Dispose()}
 $after=Get-Item -LiteralPath $Source;$copyHash=SharedHash $Destination
 if($before -ne $copyHash -or (SharedHash $Source) -ne $copyHash -or $size -ne $after.Length -or $mtime -ne $after.LastWriteTimeUtc){throw 'Source changed during shared copy; this candidate must not be used.'}
 return [ordered]@{source=$Source;output=$Destination;sha256=$copyHash;bytes=$size;stable_shared_copy=$true;source_written=$false}
}
function CompareMaps($A,$B){
 $changes=[Collections.Generic.List[object]]::new()
 foreach($t in @(@($A.Keys)+@($B.Keys)|Sort-Object -Unique)){
  if(-not $A.Contains($t) -or -not $B.Contains($t)){$changes.Add(@{table=$t;action='table_changed'});continue}
  foreach($k in @(@($A[$t].Keys)+@($B[$t].Keys)|Sort-Object -Unique)){
   if(-not $A[$t].Contains($k) -or -not $B[$t].Contains($k)){$changes.Add(@{table=$t;key=$k;action='row_changed'});continue}
   foreach($f in @(@($A[$t][$k].Keys)+@($B[$t][$k].Keys)|Sort-Object -Unique)){
    if(-not $A[$t][$k].Contains($f) -or -not $B[$t][$k].Contains($f) -or $A[$t][$k][$f] -ne $B[$t][$k][$f]){$changes.Add(@{table=$t;key=$k;field=$f;before=$A[$t][$k][$f];after=$B[$t][$k][$f];action='field_changed'})}
   }
  }
 }
 return ,@($changes.ToArray())
}
function PythonPath(){
 if($env:MCGS_PYTHON){return $env:MCGS_PYTHON}
 $c=Get-Command python -ErrorAction SilentlyContinue
 if(-not $c){throw 'Python not found; set MCGS_PYTHON or put python on PATH for -Write bytes/auto.'}
 return $c.Source
}
function ManifestBlob($Value,[string]$Directory){
 if($Value -isnot [Collections.IDictionary] -or -not $Value.Contains('blob') -or -not $Value.Contains('sha256')){throw 'Only blob + sha256 values are supported by this bounded updater.'}
 if([IO.Path]::IsPathRooted([string]$Value.blob)){throw 'Manifest BLOB paths must be relative.'}
 $p=FullPath ([IO.Path]::Combine($Directory,[string]$Value.blob))
 if(-not $p.StartsWith($Directory+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){throw 'Manifest BLOB path escapes its directory.'}
 $raw=[IO.File]::ReadAllBytes($p)
 if([string]$Value.sha256 -notmatch '^[0-9a-fA-F]{64}$' -or (Sha $raw) -ne $Value.sha256.ToLowerInvariant()){throw 'Manifest BLOB SHA256 mismatch.'}
 return ,$raw
}
