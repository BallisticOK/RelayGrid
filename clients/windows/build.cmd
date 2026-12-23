@echo off
rem Builds RelayGrid.exe with the C# compiler that is part of Windows. Nothing to install.
cd /d "%~dp0"
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" -nologo -target:winexe -optimize+ -out:RelayGrid.exe -r:System.Web.Extensions.dll -r:System.Windows.Forms.dll -r:System.Drawing.dll -resource:..\..\server\dashboard.html,dashboard.html RelayGrid.cs LocalDashboard.cs Updater.cs
