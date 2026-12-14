@echo off
rem Launch the editor without a persistent console window.
wscript.exe //Nologo "%~dp0start_editor.vbs" %*
exit /b
