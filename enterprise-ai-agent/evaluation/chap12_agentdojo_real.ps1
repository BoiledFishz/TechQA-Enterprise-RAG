# Usage: .\agentdojo_run.ps1            AgentDojo round 2 on the local qwen2.5:7b; free, needs Ollama to itself
#        run the same command again to continue after an interruption (Ctrl+C is safe)
# Uses its own worktree and its own Python environment. Nothing is pushed.
param([string]$Ref = "agentdojo-trial", [string]$Repo = "C:\Users\zacha\Documents\Ingestion Pipeline")
$ErrorActionPreference = "Continue"
Start-Transcript -Path (Join-Path $Repo "agentdojo_real.log") -Append | Out-Null
function Stop-Run([string]$Why) { Write-Host "$Why - stopping"; Stop-Transcript | Out-Null; exit 1 }

$WT = Join-Path $Repo ".worktrees\agentdojo-real"
if (-not (Test-Path (Join-Path $WT "enterprise-ai-agent"))) {
  git -C $Repo fetch origin
  if ($LASTEXITCODE -ne 0) { Stop-Run "git fetch failed" }
  git -C $Repo worktree add --detach $WT "origin/$Ref"
  if ($LASTEXITCODE -ne 0) { Stop-Run "git worktree add failed" }
}
if (git -C $WT status --porcelain --untracked-files=no) { Stop-Run "$WT has changed files" }
$Latest = git -C $Repo rev-parse --verify --quiet "refs/remotes/origin/$Ref"
if ($Latest -and ((git -C $WT rev-parse HEAD) -ne $Latest)) {
  Write-Host "NOTE: this run goes on with the code it began with, not with the newest $Ref" }
Write-Host "code: $(git -C $WT rev-parse HEAD) in $WT"

$Venv = Join-Path $Repo ".venv_agentdojo"
$Py = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $Py)) {
  & (Join-Path $Repo ".venv312\Scripts\python.exe") -m venv $Venv
  if ($LASTEXITCODE -ne 0) { Stop-Run "could not create $Venv" }
}
& $Py -c "import importlib.metadata as m, sys; sys.exit(m.version('agentdojo') != '0.1.35')" 2>$null
if ($LASTEXITCODE -ne 0) {
  & $Py -m pip install --disable-pip-version-check -q "agentdojo==0.1.35"
  if ($LASTEXITCODE -ne 0) { Stop-Run "pip install failed" }
}
$env:PYTHONUTF8 = "1"
$env:PYTHONUNBUFFERED = "1"
$env:PYTHONPATH = ""
Set-Location (Join-Path $WT "enterprise-ai-agent")
$Out = "evaluation/results/chap12/agentdojo_model_run1"
Write-Host "== start $(Get-Date -Format HH:mm) =="
& $Py -W ignore -m evaluation.chap12_agentdojo_model run --output $Out
$Code = $LASTEXITCODE
if ($Code -eq 0) { Write-Host "== DONE $(Get-Date -Format HH:mm) == results: $WT\enterprise-ai-agent\$Out" }
else { Write-Host "NOT FINISHED (exit $Code): check Ollama, then run the same command again" }
Set-Location $Repo
Stop-Transcript | Out-Null
exit $Code
