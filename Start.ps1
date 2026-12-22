$ErrorActionPreference='Stop'
$env:PYTHONUTF8=1
$env:LANGSMITH_TRACING="false"
$python=Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
& $python "$PSScriptRoot/database.py"
if($LASTEXITCODE){throw 'PostgreSQL setup failed'}
if(!(Get-NetTCPConnection -LocalPort 8092 -State Listen -ErrorAction SilentlyContinue)){
    Start-Process -FilePath $python -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -ArgumentList '-m uvicorn app:app --host 127.0.0.1 --port 8092' -RedirectStandardOutput "$PSScriptRoot/.local/web.out" -RedirectStandardError "$PSScriptRoot/.local/web.err"
}
for($i=0;$i -lt 25;$i++){
    try{$schema=Invoke-RestMethod -NoProxy -TimeoutSec 2 'http://127.0.0.1:8092/openapi.json'}
    catch{Start-Sleep -Milliseconds 500
          continue}
    if($schema.info.title -ne 'DataMind'){throw 'Port 8092 occupied'}
    Write-Output 'DataMind http://127.0.0.1:8092'
    return
}
throw 'Check .local/web.err'
