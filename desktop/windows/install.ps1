# Copyright © 2026 Danele Murua
# SPDX-License-Identifier: MIT
# Installs or updates the Esporga agent for the current user (no admin). Run it again to update in place.
#   install or update:  irm <server>/windows | iex
#   change ROM folder:  & ([scriptblock]::Create((irm <server>/windows))) rom-folder
#   uninstall:          & ([scriptblock]::Create((irm <server>/windows))) uninstall
# The server puts its own address in place of @ESPORGA_SERVER@ when it serves this script; $env:ESPORGA_SERVER overrides it.
& {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $Server = if ($env:ESPORGA_SERVER) { $env:ESPORGA_SERVER } else { '@ESPORGA_SERVER@' }
    if ($Server -eq ('@ESPORGA' + '_SERVER@')) { $Server = Read-Host 'Esporga server URL' }
    if ($Server -notmatch '^https?://') { throw "not a URL: $Server" }
    $Server = $Server.TrimEnd('/')
    $Data = Join-Path $env:LOCALAPPDATA 'esporga'
    $App = Join-Path $Data 'app'
    $TaskName = 'Esporga agent'
    $Shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) 'Esporga agent.lnk'
    $Config = Join-Path $Data 'agent.json'

    function Read-Config {
        if (Test-Path $Config) { try { return (Get-Content -Raw $Config | ConvertFrom-Json) } catch { } }
        return [pscustomobject]@{}
    }

    function Save-Config($cfg) {
        New-Item -ItemType Directory -Force $Data | Out-Null
        [IO.File]::WriteAllText($Config, ($cfg | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding $false))
    }

    function Select-RomFolder($current) {
        $picked = $null
        try {
            Add-Type -AssemblyName System.Windows.Forms
            $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
            $dlg.Description = 'Esporga ROM folder'
            $dlg.ShowNewFolderButton = $true
            if ($current) { $dlg.SelectedPath = $current }
            $owner = New-Object System.Windows.Forms.Form -Property @{ TopMost = $true; ShowInTaskbar = $false }
            if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { $picked = $dlg.SelectedPath }
            $owner.Dispose()
        } catch { }
        while (-not $picked) {
            $answer = Read-Host ("ROM folder" + $(if ($current) { " [$current]" } else { '' }))
            $picked = if ($answer) { $answer.Trim('"', ' ') } elseif ($current) { $current } else { $null }
        }
        New-Item -ItemType Directory -Force $picked | Out-Null
        $probe = Join-Path $picked '.esporga-write-test'
        [IO.File]::WriteAllText($probe, '')
        Remove-Item -Force $probe
        return (Resolve-Path $picked).Path
    }

    function Get-AgentProcesses {
        Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe' OR Name='esporga_runner.exe'" |
            Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith("$App\", [StringComparison]::OrdinalIgnoreCase) }
    }

    function Stop-Agent {
        if (Get-AgentProcesses) {
            New-Item -ItemType File -Force (Join-Path $Data 'stop.request') | Out-Null
            for ($i = 0; $i -lt 60 -and (Get-AgentProcesses); $i++) { Start-Sleep 1 }
        }
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Get-AgentProcesses | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        for ($i = 0; $i -lt 10 -and (Get-AgentProcesses); $i++) { Start-Sleep 1 }
        Remove-Item -Force (Join-Path $Data 'stop.request') -ErrorAction SilentlyContinue
    }

    if ($args -contains 'uninstall') {
        Stop-Agent
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        Remove-Item -Force $Shortcut -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $Data -ErrorAction SilentlyContinue
        Write-Host 'esporga agent removed'
        return
    }

    if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw "no package for $env:PROCESSOR_ARCHITECTURE" }
    $cfg = Read-Config
    $cfg | Add-Member -Force -NotePropertyName server -NotePropertyValue $Server
    if (($args -contains 'rom-folder') -or -not $cfg.rom_store) {
        $cfg | Add-Member -Force -NotePropertyName rom_store -NotePropertyValue (Select-RomFolder $cfg.rom_store)
    }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("esporga-" + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory $tmp | Out-Null
    try {
        $zip = Join-Path $tmp 'pkg.zip'
        Invoke-WebRequest -UseBasicParsing -Uri "$Server/windows/latest-x86_64" -OutFile $zip
        Expand-Archive -Path $zip -DestinationPath (Join-Path $tmp 'x')
        $new = Join-Path $tmp 'x\esporga'
        foreach ($f in 'esporga_agent.py', 'esporga_runner.exe', 'python\pythonw.exe', 'VERSION') {
            if (-not (Test-Path (Join-Path $new $f))) { throw "bad package: $f missing" }
        }
        New-Item -ItemType Directory -Force $Data | Out-Null
        Stop-Agent
        Save-Config $cfg
        if (Test-Path "$App.old") { Remove-Item -Recurse -Force "$App.old" }
        if (Test-Path $App) { Rename-Item $App "$App.old" }
        Move-Item $new $App
        if (Test-Path "$App.old") { Remove-Item -Recurse -Force "$App.old" }
    } finally {
        Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    }

    $py = Join-Path $App 'python\pythonw.exe'
    $script = Join-Path $App 'esporga_agent.py'
    $user = "$env:USERDOMAIN\$env:USERNAME"
    $how = 'scheduled task'
    try {
        $action = New-ScheduledTaskAction -Execute $py -Argument "`"$script`"" -WorkingDirectory $App
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
        Remove-Item -Force $Shortcut -ErrorAction SilentlyContinue
        Start-ScheduledTask -TaskName $TaskName
    } catch {
        $how = 'startup folder'
        $lnk = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
        $lnk.TargetPath = $py
        $lnk.Arguments = "`"$script`""
        $lnk.WorkingDirectory = $App
        $lnk.Save()
        Start-Process -FilePath $py -ArgumentList "`"$script`"" -WorkingDirectory $App
    }

    Write-Host "esporga agent $((Get-Content (Join-Path $App 'VERSION')).Trim()) installed in $App ($how)"
    $free = try { ' ({0:N0} GiB free)' -f ((Get-PSDrive ((Resolve-Path $cfg.rom_store).Drive.Name)).Free / 1GB) } catch { '' }
    Write-Host "ROM folder $($cfg.rom_store)$free"
    $status = Join-Path $Data 'status.json'
    Remove-Item -Force $status -ErrorAction SilentlyContinue
    for ($i = 0; $i -lt 45; $i++) {
        Start-Sleep 1
        if (-not (Test-Path $status)) { continue }
        try { $s = Get-Content -Raw $status | ConvertFrom-Json } catch { continue }
        if ($s.enrolled -or $s.code) { break }
    }
    & (Join-Path $App 'python\python.exe') $script status
} @args
