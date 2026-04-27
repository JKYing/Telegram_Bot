param(
    [string]$Python = "python",
    [string]$Location = "United States",
    [int]$MaxPages = 5
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$OutputDir = Join-Path $ProjectRoot "output"

& $Python (Join-Path $ProjectRoot "linkedin_jobs_scraper.py") `
    --keywords "Data Scientist" "Data Analyst" `
    --location $Location `
    --max-pages $MaxPages `
    --output-dir $OutputDir
