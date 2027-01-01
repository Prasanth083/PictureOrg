param(
    [Parameter(Mandatory = $true)]
    [string]$PythonPath,
    [int]$Port = 41731
)

$ruleName = 'PictureOrg Wi-Fi Access'
try {
    $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if ($existing) {
        Write-Host 'PictureOrg Windows Firewall rule already exists.'
        exit 0
    }

    New-NetFirewallRule `
        -DisplayName $ruleName `
        -Description 'Allow PictureOrg access from devices on the local subnet only.' `
        -Direction Inbound `
        -Action Allow `
        -Protocol TCP `
        -LocalPort $Port `
        -RemoteAddress LocalSubnet `
        -Profile Private `
        -Program $PythonPath `
        -ErrorAction Stop | Out-Null

    Write-Host 'Created a Private-network-only firewall rule for PictureOrg.'
    exit 0
}
catch {
    Write-Error "Could not configure Windows Firewall: $($_.Exception.Message)"
    exit 1
}
