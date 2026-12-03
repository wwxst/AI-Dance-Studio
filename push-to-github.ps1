$ErrorActionPreference = 'Stop'

$repoUrl = 'https://github.com/wwxst/AI-Dance-Studio.git'
$sourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("ai-dance-studio-push-" + [guid]::NewGuid().ToString('N'))
$tempRepo = Join-Path $tempRoot 'repo'

function Invoke-Git {
    param([string[]]$GitArgs)
    & git -C $tempRepo @GitArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Git command failed: git $($GitArgs -join ' ')"
    }
}

try {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw 'Git is not installed. Install Git for Windows, then run this script again.'
    }

    New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
    Write-Host 'Cloning the target repository...' -ForegroundColor Cyan
    & git clone $repoUrl $tempRepo
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not clone the GitHub repository. Check network access and GitHub authentication.'
    }

    # Copy project files into a temporary clone. Keep the remote repository's unrelated files.
    $excluded = @('.git', '.env', '.venv', 'venv', '__pycache__', '.pytest_cache', '.ruff_cache', '.mypy_cache')
    Get-ChildItem -LiteralPath $sourceDir -Force | Where-Object { $_.Name -notin $excluded } | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $tempRepo -Recurse -Force
    }

    $hasCommit = $true
    & git -C $tempRepo rev-parse --verify HEAD *> $null
    if ($LASTEXITCODE -ne 0) { $hasCommit = $false }

    if ($hasCommit) {
        $branch = 'ai-dance-studio-v0.2.0-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
        Invoke-Git @('switch', '-c', $branch)
    } else {
        $branch = 'main'
        Invoke-Git @('switch', '-c', 'main')
    }

    $authorName = (& git config --global user.name 2>$null)
    if (-not $authorName) { $authorName = Read-Host 'Enter the Git commit author name' }
    $authorEmail = (& git config --global user.email 2>$null)
    if (-not $authorEmail) { $authorEmail = Read-Host 'Enter the Git commit author email' }
    if ([string]::IsNullOrWhiteSpace($authorName) -or [string]::IsNullOrWhiteSpace($authorEmail)) {
        throw 'Git author name and email are required to create a commit.'
    }
    Invoke-Git @('config', 'user.name', $authorName)
    Invoke-Git @('config', 'user.email', $authorEmail)

    Invoke-Git @('add', '-A')
    & git -C $tempRepo diff --cached --quiet
    if ($LASTEXITCODE -eq 0) {
        Write-Host 'No changes to push; the remote repository already contains these files.' -ForegroundColor Yellow
        exit 0
    }

    Invoke-Git @('commit', '-m', 'Add AI Dance Studio v0.2.0')
    Invoke-Git @('push', '-u', 'origin', $branch)

    Write-Host "Successfully pushed branch: $branch" -ForegroundColor Green
    Write-Host "Repository: https://github.com/wwxst/AI-Dance-Studio" -ForegroundColor Green
    if ($branch -ne 'main') {
        Write-Host 'Open GitHub and create a Pull Request from this branch when ready.' -ForegroundColor Cyan
    }
}
finally {
    if (Test-Path $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
