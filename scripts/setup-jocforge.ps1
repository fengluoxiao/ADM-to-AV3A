param()
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$version = '1.2.0'
$archiveHash = 'aba91437c1e78fbc4676d2666f8749d0e32e99b9aeff869e3333c7abf3240c65'
$binaryHash = '102dc6e4b711f377d7a8f923d4a4016e45d42532ec162c10269d00c7baf318e0'
$cache = Join-Path $root '.tools/jocforge-v1.2.0'
$destination = Join-Path $root '.tools/jocforge-bin'
New-Item -ItemType Directory -Path $cache,$destination -Force | Out-Null
$archive = Join-Path $cache 'jocforge-1.2.0-windows-x86_64.zip'
if (!(Test-Path -LiteralPath $archive)) {
    Invoke-WebRequest "https://github.com/chyinan/JOCForge/releases/download/v$version/jocforge-$version-windows-x86_64.zip" -OutFile $archive
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $archiveHash) {
    throw 'JOCForge release archive checksum mismatch.'
}
Expand-Archive -LiteralPath $archive -DestinationPath $cache -Force
if ((Get-FileHash -LiteralPath "$cache/jocforge.exe" -Algorithm SHA256).Hash.ToLowerInvariant() -ne $binaryHash) {
    throw 'JOCForge executable checksum mismatch.'
}
foreach ($name in @('jocforge.exe','LICENSE','README.md','THIRD_PARTY_NOTICES.md','USAGE.txt')) {
    $sourceFile = Join-Path $cache $name
    $destinationFile = Join-Path $destination $name
    if ((Test-Path -LiteralPath $destinationFile) -and
        (Get-FileHash -LiteralPath $sourceFile -Algorithm SHA256).Hash -eq
        (Get-FileHash -LiteralPath $destinationFile -Algorithm SHA256).Hash) {
        continue
    }
    Copy-Item -LiteralPath $sourceFile -Destination $destinationFile -Force
}
@{ version = $version; repository = 'https://github.com/chyinan/JOCForge'; archive_sha256 = $archiveHash; executable_sha256 = $binaryHash } |
    ConvertTo-Json | Set-Content "$destination/build.json" -Encoding utf8
Write-Host "JOCForge $version ready: $destination"
