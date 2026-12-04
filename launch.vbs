' 工业智能体初级 console - windowless launcher.
' The desktop shortcut runs this file with wscript.exe.
Option Explicit

Dim sh, fso, base, cmd

Set sh  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

base = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = base

cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & base & "\launch.ps1"""
sh.Run cmd, 0, False
