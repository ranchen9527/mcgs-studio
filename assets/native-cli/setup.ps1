$ErrorActionPreference = 'Stop'

# 选定 Python 解释器：环境变量优先，其次 PATH，最后退回 py 启动器
$launchArgs = @()
if ($env:MCGS_PYTHON) {
    $pythonExe = $env:MCGS_PYTHON
} else {
    $found = Get-Command python -ErrorAction SilentlyContinue
    if ($found) {
        $pythonExe = $found.Source
    } else {
        $pythonExe = (Get-Command py -ErrorAction Stop).Source
        $launchArgs = @('-3')
    }
}

& $pythonExe @launchArgs (Join-Path $PSScriptRoot 'scripts/mcgs_file.py') doctor --workdir $PSScriptRoot
if ($LASTEXITCODE -ne 0) {
    throw '环境自检未通过，请查看上面的诊断输出。'
}

Write-Host '环境就绪：可直接读写 MCP 工程文件，无需安装额外依赖。'
