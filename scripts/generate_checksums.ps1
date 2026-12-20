$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$files = @(
    (Join-Path $root "dist\Third-Party-Licenses.zip"),
    (Join-Path $root "dist\Source-Materials.zip"),
    (Join-Path $root "dist\EdgeTTSGui-Portable.exe"),
    (Join-Path $root "dist\EdgeTTSGui-Setup.exe")
)

$lines = foreach ($file in $files) {
    if (-not (Test-Path -LiteralPath $file)) {
        throw "Missing release artifact: $file"
    }

    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($file)
    try {
        $bytes = $sha256.ComputeHash($stream)
        $hash = [System.BitConverter]::ToString($bytes).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $stream.Dispose()
        $sha256.Dispose()
    }
    $name = [System.IO.Path]::GetFileName($file)
    "$hash  $name"
}

$output = Join-Path $root "dist\SHA256SUMS.txt"
[System.IO.File]::WriteAllLines(
    $output,
    $lines,
    [System.Text.UTF8Encoding]::new($false)
)

Write-Host "Checksums written to $output"
