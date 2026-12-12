# Sobe backend (porta 8000) e frontend de desenvolvimento (porta 5173)
param([switch]$Mock)
$root = $PSScriptRoot
$py = if ($env:P3Q_PYTHON) { $env:P3Q_PYTHON } else { "D:\print3d-quote-runtime\venv\Scripts\python.exe" }
if ($Mock) { $env:P3Q_MOCK_AI = "true" }
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\backend'; & '$py' -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\frontend'; npm run dev"
Start-Sleep 4
Start-Process "http://localhost:5173"
