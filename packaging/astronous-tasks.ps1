<#
.SYNOPSIS
Registers, inspects and removes Windows Task Scheduler tasks for the Astronous Factory coordinator and a worker.

.DESCRIPTION
Creates per-user scheduled tasks that run without administrator rights:
- Start at sign-in for the current user
- Restart automatically on failure
- Run without a visible console window
- Append stdout and stderr to log files under <HomeDir>\logs\

This script does not install Astronous or modify system-wide services.
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet("register", "status", "remove")]
    [string]$Action,

    [string]$Machine = "machine-a",

    [string]$HomeDir = $(if ($env:ASTRONOUS_HOME) { $env:ASTRONOUS_HOME } else { Join-Path $HOME ".astronous" }),

    [string]$Command = "",

    [string]$TaskPrefix = "AstronousFactory",

    [switch]$StartNow
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Assert-SafeName {
    param(
        [string]$Label,
        [string]$Value
    )
    if ($Value -notmatch '^[A-Za-z0-9._-]+$') {
        throw "$Label must contain only letters, digits, '.', '_' or '-': '$Value'"
    }
}

function ConvertTo-SingleQuotedLiteral {
    param([string]$Value)
    return "'" + $Value.Replace("'", "''") + "'"
}

function Resolve-AstronousCommand {
    param([string]$Requested)
    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        if (Test-Path -LiteralPath $Requested) {
            return [System.IO.Path]::GetFullPath($Requested)
        }
        $found = Get-Command -Name $Requested -ErrorAction SilentlyContinue
        if ($null -ne $found) {
            return $found.Source
        }
        throw "Command not found: $Requested"
    }
    $found = Get-Command -Name "astronous" -ErrorAction SilentlyContinue
    if ($null -ne $found) {
        return $found.Source
    }
    $defaultPath = Join-Path $HOME ".local\bin\astronous.exe"
    if (Test-Path -LiteralPath $defaultPath) {
        return $defaultPath
    }
    throw "Could not find 'astronous' on PATH or at '$defaultPath'. Pass -Command PATH."
}

function Get-TaskDefinitions {
    param(
        [string]$Prefix,
        [string]$MachineName
    )
    return @(
        @{
            Role        = "coordinator"
            TaskName    = "$Prefix-Coordinator"
            Description = "Astronous Factory coordinator"
            LogStem     = "coordinator"
            Arguments   = @("start")
        },
        @{
            Role        = "worker"
            TaskName    = "$Prefix-Worker-$MachineName"
            Description = "Astronous Factory worker of machine $MachineName"
            LogStem     = "worker-$MachineName"
            Arguments   = @("worker", $MachineName)
        }
    )
}

function Write-LauncherScript {
    param(
        [string]$LauncherPath,
        [string]$ResolvedHome,
        [string]$ResolvedCommand,
        [string[]]$CommandArguments,
        [string]$OutLogPath,
        [string]$ErrLogPath
    )
    $argLiterals = ($CommandArguments | ForEach-Object { ConvertTo-SingleQuotedLiteral $_ }) -join ", "
    $scriptBody = @"
Set-StrictMode -Version Latest
`$ErrorActionPreference = 'Stop'

`$env:ASTRONOUS_HOME = $(ConvertTo-SingleQuotedLiteral $ResolvedHome)
`$command = $(ConvertTo-SingleQuotedLiteral $ResolvedCommand)
`$arguments = @($argLiterals)
`$outLog = $(ConvertTo-SingleQuotedLiteral $OutLogPath)
`$errLog = $(ConvertTo-SingleQuotedLiteral $ErrLogPath)

function Format-WindowsArgument {
    param([string]`$Value)
    if (`$Value.Length -gt 0 -and `$Value -notmatch '[\s"]') {
        return `$Value
    }
    `$escaped = [regex]::Replace(`$Value, '(\\*)"', '`$1`$1\"')
    `$escaped = [regex]::Replace(`$escaped, '(\\+)$', '`$1`$1')
    return '"' + `$escaped + '"'
}

`$logDir = Split-Path -Parent `$outLog
if (-not (Test-Path -LiteralPath `$logDir)) {
    New-Item -ItemType Directory -Path `$logDir -Force | Out-Null
}

`$psi = New-Object System.Diagnostics.ProcessStartInfo
`$psi.FileName = `$command
`$psi.Arguments = ((`$arguments | ForEach-Object { Format-WindowsArgument `$_ }) -join ' ')
`$psi.WorkingDirectory = `$env:ASTRONOUS_HOME
`$psi.UseShellExecute = `$false
`$psi.CreateNoWindow = `$true
`$psi.RedirectStandardOutput = `$true
`$psi.RedirectStandardError = `$true

`$outStream = New-Object System.IO.FileStream(`$outLog, [System.IO.FileMode]::Append, [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite, 1)
`$errStream = New-Object System.IO.FileStream(`$errLog, [System.IO.FileMode]::Append, [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite, 1)
try {
    `$process = [System.Diagnostics.Process]::Start(`$psi)
    try {
        `$outTask = `$process.StandardOutput.BaseStream.CopyToAsync(`$outStream)
        `$errTask = `$process.StandardError.BaseStream.CopyToAsync(`$errStream)
        `$process.WaitForExit()
        [System.Threading.Tasks.Task]::WaitAll(@(`$outTask, `$errTask))
        exit `$process.ExitCode
    } finally {
        `$process.Dispose()
    }
} finally {
    `$outStream.Dispose()
    `$errStream.Dispose()
}
"@
    $utf8WithBom = New-Object System.Text.UTF8Encoding($true)
    [System.IO.File]::WriteAllText($LauncherPath, $scriptBody, $utf8WithBom)
}

function Register-FactoryTasks {
    param(
        [array]$Definitions,
        [string]$ResolvedHome,
        [string]$ResolvedCommand,
        [bool]$ShouldStart
    )
    $logsDir = Join-Path $ResolvedHome "logs"
    $tasksDir = Join-Path $ResolvedHome "tasks"
    New-Item -ItemType Directory -Path $logsDir -Force | Out-Null
    New-Item -ItemType Directory -Path $tasksDir -Force | Out-Null

    $userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $powershellExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
    $principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 999 `
        -RestartInterval (New-TimeSpan -Minutes 1) `
        -MultipleInstances IgnoreNew

    foreach ($definition in $Definitions) {
        $launcherPath = Join-Path $tasksDir "$($definition.TaskName).ps1"
        $outLog = Join-Path $logsDir "$($definition.LogStem).out.log"
        $errLog = Join-Path $logsDir "$($definition.LogStem).err.log"
        Write-LauncherScript `
            -LauncherPath $launcherPath `
            -ResolvedHome $ResolvedHome `
            -ResolvedCommand $ResolvedCommand `
            -CommandArguments $definition.Arguments `
            -OutLogPath $outLog `
            -ErrLogPath $errLog

        $actionArgs = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$launcherPath`""
        $taskAction = New-ScheduledTaskAction `
            -Execute $powershellExe `
            -Argument $actionArgs `
            -WorkingDirectory $ResolvedHome

        Register-ScheduledTask `
            -TaskName $definition.TaskName `
            -Description $definition.Description `
            -Action $taskAction `
            -Trigger $trigger `
            -Principal $principal `
            -Settings $settings `
            -Force | Out-Null

        Write-Output "registered $($definition.TaskName) (logs: $outLog, $errLog)"
        if ($ShouldStart) {
            Start-ScheduledTask -TaskName $definition.TaskName
        }
    }
}

function Show-FactoryTaskStatus {
    param([array]$Definitions)
    foreach ($definition in $Definitions) {
        $task = Get-ScheduledTask -TaskName $definition.TaskName -ErrorAction SilentlyContinue
        if ($null -eq $task) {
            Write-Output "$($definition.TaskName): not registered"
            continue
        }
        $info = Get-ScheduledTaskInfo -TaskName $definition.TaskName
        Write-Output "$($definition.TaskName): $($task.State) (last_result=$($info.LastTaskResult), last_run=$($info.LastRunTime))"
    }
}

function Remove-FactoryTasks {
    param(
        [array]$Definitions,
        [string]$ResolvedHome
    )
    $tasksDir = Join-Path $ResolvedHome "tasks"
    foreach ($definition in $Definitions) {
        $task = Get-ScheduledTask -TaskName $definition.TaskName -ErrorAction SilentlyContinue
        if ($null -ne $task) {
            if ($task.State -eq "Running") {
                Stop-ScheduledTask -TaskName $definition.TaskName -ErrorAction SilentlyContinue
            }
            Unregister-ScheduledTask -TaskName $definition.TaskName -Confirm:$false
            Write-Output "removed $($definition.TaskName)"
        } else {
            Write-Output "not registered: $($definition.TaskName)"
        }
        $launcherPath = Join-Path $tasksDir "$($definition.TaskName).ps1"
        if (Test-Path -LiteralPath $launcherPath) {
            Remove-Item -LiteralPath $launcherPath -Force
        }
    }
}

Assert-SafeName -Label "Machine" -Value $Machine
Assert-SafeName -Label "TaskPrefix" -Value $TaskPrefix

$resolvedHome = [System.IO.Path]::GetFullPath($HomeDir)
$definitions = Get-TaskDefinitions -Prefix $TaskPrefix -MachineName $Machine

switch ($Action) {
    "register" {
        $resolvedCommand = Resolve-AstronousCommand -Requested $Command
        Register-FactoryTasks `
            -Definitions $definitions `
            -ResolvedHome $resolvedHome `
            -ResolvedCommand $resolvedCommand `
            -ShouldStart ([bool]$StartNow)
    }
    "status" {
        Show-FactoryTaskStatus -Definitions $definitions
    }
    "remove" {
        Remove-FactoryTasks -Definitions $definitions -ResolvedHome $resolvedHome
    }
}
