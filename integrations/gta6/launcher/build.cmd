@echo off
rem Builds GTA6-Direct.exe with the C# compiler that is part of Windows. Usage: build.cmd [output folder]
cd /d "%~dp0"
set "OUT=%~1"
if "%OUT%"=="" set "OUT=%~dp0."
set "NET=%WINDIR%\Microsoft.NET\Framework64\v4.0.30319"
"%NET%\csc.exe" -nologo -target:winexe -optimize+ -out:"%OUT%\GTA6-Direct.exe" -r:System.Windows.Forms.dll -r:Microsoft.VisualBasic.dll -r:"%NET%\WPF\PresentationFramework.dll" -r:"%NET%\WPF\PresentationCore.dll" -r:"%NET%\WPF\WindowsBase.dll" -r:System.Xaml.dll -r:System.Web.Extensions.dll GTA6Direct.cs LauncherSettings.cs SlopySettings.cs Splash.cs
