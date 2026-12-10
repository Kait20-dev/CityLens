$ErrorActionPreference = 'Stop'
$repository = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
Set-Location -LiteralPath $repository
& 'dataset.local/venv-gpu/Scripts/python.exe' 'research/advanced_vision/tools/interactive_debug.py' 'dataset.local/Screencast From 2026-12-10 17-29-40.mp4' '--profile' 'research/advanced_vision/configs/recovery_cuda.json'
