@echo off
setlocal
cd /d "%~dp0"
title RimeFlow 2.1 - isolated preview
echo Opening http://127.0.0.1:18930 - Ctrl+C to stop.
if exist "%~dp0.runtime\llama_cpp\__init__.py" set "PYTHONPATH=%~dp0.runtime;%PYTHONPATH%"
python -B -X utf8 core\app.py --preview --open-browser --gguf qwen2.5:0.5b
if errorlevel 1 pause
endlocal
