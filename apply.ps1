param(
  [Parameter(Mandatory=$true)][string]$Target
)
# Target must be the Freehand Python package directory: it contains server.py and a web/ folder.
#   CLI (uv):   $env:APPDATA\uv\tools\freehand-ai\Lib\site-packages\freehand
#   Source:     C:\path\to\FreeHand\src\freehand
# This patch is built on Freehand 0.2.2 with the conversation-recall patch present. It only
# replaces the files that manual conversation pruning changes; recall.py and the locale files
# already in the target are left as they are.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$source = Join-Path $here 'freehand'
if (-not (Test-Path (Join-Path $Target 'server.py'))) { throw "No server.py under $Target" }
if (-not (Test-Path (Join-Path $Target 'control.py'))) { throw "No control.py under $Target" }
if (-not (Test-Path (Join-Path $Target 'recall.py'))) {
  Write-Warning "recall.py was not found in $Target. This patch's server.py/app.js keep the conversation-recall feature, so apply the conversation-recall patch first on a clean install."
}
if (-not (Test-Path (Join-Path $Target 'web'))) { throw "No web/ under $Target" }

$top = @('conversation_pruner.py', 'control.py', 'server.py')
$web = @('app.js', 'index.html', 'app.css', 'i18n.js')
foreach ($name in $top) {
  Copy-Item (Join-Path $source $name) (Join-Path $Target $name) -Force
}
foreach ($name in $web) {
  Copy-Item (Join-Path (Join-Path $source 'web') $name) (Join-Path (Join-Path $Target 'web') $name) -Force
}

Write-Host "Applied conversation-pruner patch to $Target"
Write-Host "Restart the background web server or quit and reopen the desktop app to take effect."
