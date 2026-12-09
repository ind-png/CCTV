$ErrorActionPreference = 'Stop'
$uri = 'http://127.0.0.1:8000/api/shutdown'

try {
    $response = Invoke-RestMethod -Uri $uri -Method Post -TimeoutSec 5
    Write-Output $response.message
} catch {
    throw "Could not request a graceful shutdown from the Camera Inspector backend at http://localhost:8000. $($_.Exception.Message)"
}

$deadline = (Get-Date).AddSeconds(10)
do {
    Start-Sleep -Milliseconds 250
    $listener = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
} while ($listener -and (Get-Date) -lt $deadline)

if ($listener) {
    throw "The backend received the shutdown request but port 8000 is still listening. Stop the Python process from its terminal or inspect the process using port 8000."
}

Write-Output 'Backend stopped; port 8000 is closed.'
