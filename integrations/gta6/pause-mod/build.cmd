@echo off
rem Usage: build.cmd <VISE source folder> <output folder>
rem VISE source: https://github.com/letilav0/VISE (tag v0.9.5)
call "%ProgramFiles(x86)%\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" >nul 2>nul || exit /b 1
cd /d "%~2" || exit /b 1
cl /nologo /std:c++20 /O2 /MT /EHsc /W4 /permissive- /utf-8 /D_CRT_SECURE_NO_WARNINGS /I "%~1\sdk\include" /I "%~1\core\include" /LD "%~dp0relaygrid-pause.cpp" /Fe:relaygrid-pause.asi /link winhttp.lib user32.lib
