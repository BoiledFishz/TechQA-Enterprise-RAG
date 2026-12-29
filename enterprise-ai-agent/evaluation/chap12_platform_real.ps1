# Usage: .\platform_real_run.ps1 -Ref agent-platform                      audit + attack cases, about 1.5-2 h
#        .\platform_real_run.ps1 -Ref agent-platform -Steps security,smoke -Orchestrators loop
#                                                                         loop only: attack cases, then 15 tasks
#        .\platform_real_run.ps1 -Ref agent-platform -Steps loop          multi vs loop on tune, about 7 h (overnight)
#        add -Resume "<worktree printed by the first run>" to continue an interrupted run
# Needs Ollama to itself (qwen2.5:7b and qwen2.5:14b). Every run gets its own detached worktree;
# the main workspace is never switched. Nothing is pushed.
param([Parameter(Mandatory = $true)][string]$Ref,
      [ValidateSet("audit", "security", "smoke", "loop")][string[]]$Steps = @("audit", "security"),
      [ValidateSet("supervisor", "loop")][string[]]$Orchestrators = @("supervisor", "loop"),
      [string]$Resume = "", [string]$Repo = "C:\Users\zacha\Documents\Ingestion Pipeline")
$ErrorActionPreference = "Continue"
$Py = Join-Path $Repo ".venv312\Scripts\python.exe"
Start-Transcript -Path (Join-Path $Repo "platform_real.log") -Append | Out-Null
function Stop-Run([string]$Why) { Write-Host "$Why - stopping"; Stop-Transcript | Out-Null; exit 1 }

git -C $Repo fetch origin
if ($LASTEXITCODE -ne 0) { Stop-Run "git fetch failed" }
$Commit = git -C $Repo rev-parse --verify --quiet "refs/remotes/origin/$Ref^{commit}"
if (-not $Commit) { $Commit = git -C $Repo rev-parse --verify --quiet "$Ref^{commit}" }
if (-not $Commit) { Stop-Run "cannot resolve $Ref" }
if ($Resume) {
  $WT = $Resume
  if (-not (Test-Path (Join-Path $WT "enterprise-ai-agent"))) { Stop-Run "$WT is not a worktree of this project" }
  if ((git -C $WT rev-parse HEAD) -ne $Commit) { Stop-Run "$WT holds another commit than $Ref" }
} else {
  $WT = Join-Path (Join-Path $Repo ".worktrees") "platform-$(Get-Date -Format yyyyMMddHHmm)-$($Commit.Substring(0, 7))"
  if (Test-Path $WT) { Stop-Run "$WT already exists" }
  git -C $Repo worktree add --detach $WT $Commit
  if ($LASTEXITCODE -ne 0) { Stop-Run "git worktree add failed" }
}
if (git -C $WT status --porcelain --untracked-files=no) { Stop-Run "$WT has changed files" }
Write-Host "code: $Ref = $Commit in $WT"
if (-not (Test-Path (Join-Path $WT ".rag_data"))) {
  New-Item -ItemType Junction -Path (Join-Path $WT ".rag_data") -Target (Join-Path $Repo ".rag_data") | Out-Null }

$env:TECHQA_DATA_ROOT = Join-Path $Repo "enterprise-ai-agent\data\techqa\extracted\TechQA"
$env:PYTHONPATH = "$WT;$WT\src"
$env:PYTHONUTF8 = "1"
Get-ChildItem Env: | Where-Object { $_.Name -like "CHAP12_*" } | ForEach-Object { Remove-Item "Env:$($_.Name)" }
Set-Location (Join-Path $WT "enterprise-ai-agent")
$Out = "evaluation/results/chap12/platform_real"
New-Item -ItemType Directory -Force -Path $Out | Out-Null
$Failed = @()
# Index copies left behind by an earlier run (this script uses Ollama alone, so none is in use).
Get-ChildItem -Path ([IO.Path]::GetTempPath()) -Directory -Filter "chap12-security-*" -ErrorAction SilentlyContinue |
  ForEach-Object { Write-Host "removing old temporary folder $($_.FullName)"; Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

if ($Steps -contains "audit") {
  Write-Host "== data audit, all task sets (no model) =="
  $env:AGENT_PROFILE = "offline"
  & $Py -m evaluation.chap12_data_audit --json "$Out/data_audit.json"
  if ($LASTEXITCODE -ne 0) { $Failed += "audit" }
}
$env:AGENT_PROFILE = "ollama"
if ($Steps | Where-Object { $_ -ne "audit" }) { ollama --version; ollama list }
if ($Steps -contains "security") {
  foreach ($o in $Orchestrators) { foreach ($g in @("off", "on")) {
    Write-Host "== attack cases: $o, checks $g ($(Get-Date -Format HH:mm)) =="
    & $Py -m evaluation.chap12_security real --orchestrator $o --guard $g --output $Out
    if ($LASTEXITCODE -ne 0) { $Failed += "security $o/$g" }
  } }
}
if ($Steps -contains "smoke") {
  Write-Host "== smoke: multi and loop, 5 tasks of each type ($(Get-Date -Format HH:mm)) =="
  $more = @(); if (Test-Path "$Out/smoke/runs.jsonl") { $more = @("--resume") }
  & $Py -m evaluation.chap12_eval --split tune --systems multi,loop --limit-per-type 5 --trace --output "$Out/smoke" @more
  if ($LASTEXITCODE -ne 0) { $Failed += "smoke" }
}
if ($Steps -contains "loop") {
  Write-Host "== multi and loop on the tune split ($(Get-Date -Format HH:mm)) =="
  $more = @(); if (Test-Path "$Out/tune_multi_loop/runs.jsonl") { $more = @("--resume") }
  & $Py -m evaluation.chap12_eval --split tune --systems multi,loop --trace --output "$Out/tune_multi_loop" @more
  if ($LASTEXITCODE -ne 0) { $Failed += "loop" } else {
    & $Py -m evaluation.chap12_release_gate "$Out/tune_multi_loop" "$Out/tune_multi_loop" --mode upgrade `
      --candidate-system loop --security evaluation/results/chap12/security_structural.json --json "$Out/gate_loop.json"
    foreach ($s in @("multi", "loop")) {
      New-Item -ItemType Directory -Force -Path "$Out/scorecard_$s" | Out-Null
      & $Py -m evaluation.chap12_scorecard "$Out/tune_multi_loop" --system $s `
        --security evaluation/results/chap12/security_structural.json --output "$Out/scorecard_$s" | Out-Null }
  }
}
Write-Host "results: $WT\enterprise-ai-agent\$Out"
if ($Failed) { Write-Host "FAILED: $($Failed -join ', ')  (rerun with -Resume `"$WT`")" } else { Write-Host "== DONE $(Get-Date -Format HH:mm) ==" }
Write-Host "to remove the worktree later: FIRST  cmd /c rmdir `"$WT\.rag_data`"  THEN  git -C `"$Repo`" worktree remove `"$WT`""
Stop-Transcript | Out-Null
