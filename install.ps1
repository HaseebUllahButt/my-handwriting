& {
    $ErrorActionPreference = 'Stop'
    $AppHome = $env:MY_HANDWRITING_HOME
    if (-not $AppHome) { $AppHome = Join-Path $env:USERPROFILE '.my-handwriting' }
    $App = Join-Path $AppHome 'app'
    $Bin = Join-Path $env:USERPROFILE '.local\bin'
    $Stage = Join-Path $AppHome ("install-" + [guid]::NewGuid().ToString('N'))
    $PreviousApp = Join-Path $Stage 'previous'
    New-Item -ItemType Directory -Path $Bin, $Stage -Force | Out-Null

    try {
        $UvLocal = Join-Path $Bin 'uv.exe'
        $Uv = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue
        if (Test-Path $UvLocal) {
            $UvPath = $UvLocal
        } elseif ($Uv) {
            $UvPath = $Uv.Source
        } else {
            Write-Host 'Installing uv to start My Handwriting...'
            $PreviousInstallDir = $env:UV_INSTALL_DIR
            $PreviousModifyPath = $env:UV_NO_MODIFY_PATH
            try {
                $env:UV_INSTALL_DIR = $Bin
                $env:UV_NO_MODIFY_PATH = '1'
                powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
                if ($LASTEXITCODE -ne 0 -or -not (Test-Path $UvLocal)) {
                    throw 'Could not install uv. Run the install command again.'
                }
            } finally {
                $env:UV_INSTALL_DIR = $PreviousInstallDir
                $env:UV_NO_MODIFY_PATH = $PreviousModifyPath
            }
            $UvPath = $UvLocal
        }

        Write-Host 'Installing My Handwriting...'
        $Zip = Join-Path $Stage 'source.zip'
        Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/HaseebUllahButt/my-handwriting/archive/refs/heads/main.zip' -OutFile $Zip
        Expand-Archive -LiteralPath $Zip -DestinationPath $Stage
        $Source = Join-Path $Stage 'my-handwriting-main'
        foreach ($Item in @('server.py', 'handwriting.py', 'shapes.npz', 'web\index.html')) {
            if (-not (Test-Path -LiteralPath (Join-Path $Source $Item) -PathType Leaf)) {
                throw 'The download is incomplete. Run the install command again.'
            }
        }

        if (Test-Path -LiteralPath $App) { Move-Item -LiteralPath $App -Destination $PreviousApp }
        Move-Item -LiteralPath $Source -Destination $App

        $Launcher = Join-Path $Bin 'my-handwriting.cmd'
        @'
@echo off
setlocal
set "APP_HOME=%MY_HANDWRITING_HOME%"
if not defined APP_HOME set "APP_HOME=%USERPROFILE%\.my-handwriting"
set "UV_BIN=%~dp0uv.exe"
if not exist "%UV_BIN%" set "UV_BIN=uv.exe"
cd /d "%APP_HOME%\app" || exit /b 1
"%UV_BIN%" run --offline server.py %*
exit /b %ERRORLEVEL%
'@ | Set-Content -LiteralPath $Launcher -Encoding Ascii

        $UserPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if (($UserPath -split ';') -notcontains $Bin) {
            $NewPath = (@($UserPath, $Bin) | Where-Object { $_ }) -join ';'
            [Environment]::SetEnvironmentVariable('Path', $NewPath, 'User')
        }
        if (($env:Path -split ';') -notcontains $Bin) { $env:Path += ";$Bin" }

        $Programs = [Environment]::GetFolderPath('Programs')
        $Shell = New-Object -ComObject WScript.Shell
        $Shortcut = $Shell.CreateShortcut((Join-Path $Programs 'My Handwriting.lnk'))
        $Shortcut.TargetPath = $Launcher
        $Shortcut.WorkingDirectory = $App
        $Shortcut.Save()
    } finally {
        if ((Test-Path -LiteralPath $PreviousApp) -and -not (Test-Path -LiteralPath $App)) {
            Move-Item -LiteralPath $PreviousApp -Destination $App
        }
        Remove-Item -LiteralPath $Stage -Recurse -Force
    }

    Write-Host 'Next time, open My Handwriting from the Start menu.'
    Write-Host 'Opening My Handwriting. Keep this window open while you use it.'
    Push-Location -LiteralPath $App
    try {
        & $UvPath run server.py
    } finally {
        Pop-Location
    }
}
