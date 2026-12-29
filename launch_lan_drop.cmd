@echo off
rem LAN-Drop launcher: starts the local server without keeping a console open
rem and opens an isolated Edge/Chrome app window on http://127.0.0.1:8803/host.
setlocal
set "LANDROP_ROOT=%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "%LANDROP_ROOT%launch_lan_drop.py" %*
) else (
  start "" /min python "%LANDROP_ROOT%launch_lan_drop.py" %*
)
endlocal
