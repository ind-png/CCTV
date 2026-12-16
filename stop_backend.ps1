$ErrorActionPreference = 'Stop'
$uri = 'http://127.0.0.1:3003/api/shutdown'

try {
    $response = Invoke-RestMethod -Uri $uri -Method Post -TimeoutSec 5
    Write-Output $response.message
} catch {
    throw "Could not request a graceful shutdown from the Camera Inspector backend at http://localhost:3003. $($_.Exception.Message)"
}

$deadline = (Get-Date).AddSeconds(10)
do {
    Start-Sleep -Milliseconds 250
    $listener = Get-NetTCPConnection -LocalPort 3003 -State Listen -ErrorAction SilentlyContinue
} while ($listener -and (Get-Date) -lt $deadline)

if ($listener) {
    throw "The backend received the shutdown request but port 3003 is still listening. Stop the Python process from its terminal or inspect the process using port 3003."
}

Write-Output 'Backend stopped; port 3003 is closed.'
