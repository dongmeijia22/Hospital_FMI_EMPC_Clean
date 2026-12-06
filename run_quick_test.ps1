param([string]$Python='D:\python\python.exe')
& $Python -B (Join-Path $PSScriptRoot 'smoke_test.py')
exit $LASTEXITCODE
