# Shows one reminder: a Windows toast (with a sound) and, if toasts are not
# available, a tray balloon or a message box. Started by Windows Task Scheduler
# (or by reminders.py --wait). Runs in Windows PowerShell 5.1, which has WinRT.
# Text arrives base64-encoded (UTF-8) so any language and quotes are safe.
param(
  [string]$Id = '',
  [string]$Title64 = '',
  [string]$Body64 = '',
  [string]$TaskName = ''
)
$ErrorActionPreference = 'Stop'

function Decode([string]$s) {
  if (-not $s) { return '' }
  try { return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s)) } catch { return '' }
}
function Write-FireLog([string]$text) {
  try {
    $log = Join-Path $PSScriptRoot 'fired.log'
    if ((Test-Path $log) -and (Get-Item $log).Length -gt 65536) { Remove-Item $log -Force }
    Add-Content -Path $log -Encoding UTF8 -Value ("{0:yyyy-MM-dd HH:mm:ss} #{1} {2}" -f (Get-Date), $Id, $text)
  } catch { }
}

$title = Decode $Title64
$body = Decode $Body64
if (-not $title) { $title = 'Reminder' }
if (-not $body) { $body = $title }
$how = 'none'

# 1) Toast notification. "reminder" scenario keeps it on screen until dismissed.
try {
  $null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
  $null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
  $t = [Security.SecurityElement]::Escape($title)
  $b = [Security.SecurityElement]::Escape($body)
  $xml = "<toast scenario=`"reminder`"><visual><binding template=`"ToastGeneric`"><text>$t</text><text>$b</text></binding></visual>" +
         "<actions><action content=`"`" arguments=`"dismiss`" activationType=`"system`"/></actions>" +
         "<audio silent=`"true`"/></toast>"
  $doc = New-Object Windows.Data.Xml.Dom.XmlDocument
  $doc.LoadXml($xml)
  $toast = New-Object Windows.UI.Notifications.ToastNotification $doc
  $toast.Tag = "reminder-$Id"
  $toast.Group = 'assistant-reminders'
  # Windows PowerShell's own app id, so no app registration is needed.
  $appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
  [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
  $how = 'toast'
} catch {
  Write-FireLog ("toast failed: " + $_.Exception.Message)
}

# 2) Sound (played here rather than by the toast, so it rings even if notification sounds are off).
try {
  $wav = Join-Path $env:WINDIR 'Media\Alarm01.wav'
  if (-not (Test-Path $wav)) { $wav = Join-Path $env:WINDIR 'Media\Windows Notify Calendar.wav' }
  if (Test-Path $wav) {
    (New-Object Media.SoundPlayer $wav).PlaySync()
  } else {
    [Media.SystemSounds]::Exclamation.Play(); Start-Sleep -Seconds 1
  }
} catch {
  try { [Console]::Beep(880, 400); [Console]::Beep(880, 400) } catch { }
}

# 3) Fallbacks: tray balloon, then msg.exe.
if ($how -eq 'none') {
  try {
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    $ni = New-Object System.Windows.Forms.NotifyIcon
    $ni.Icon = [System.Drawing.SystemIcons]::Information
    $ni.BalloonTipTitle = $title
    $ni.BalloonTipText = $body
    $ni.Visible = $true
    $ni.ShowBalloonTip(15000)
    $how = 'balloon'
    Start-Sleep -Seconds 15
    $ni.Dispose()
  } catch {
    Write-FireLog ("balloon failed: " + $_.Exception.Message)
    try { & msg.exe $env:USERNAME /TIME:3600 "$title - $body"; $how = 'msg' } catch { }
  }
}

Write-FireLog "shown via $how"

# 4) One-time task: remove it now that it has fired.
if ($TaskName) {
  try { & schtasks.exe /Delete /TN $TaskName /F | Out-Null } catch { }
}
