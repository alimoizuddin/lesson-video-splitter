@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "video_splitter.py"
) else (
  python "video_splitter.py"
)

endlocal
