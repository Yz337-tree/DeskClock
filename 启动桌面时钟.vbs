' DeskClock launcher: starts the desktop clock without any console window.
' If DeskClock is already running, the existing instance opens its settings panel.
Option Explicit
Dim sh, fso, here, pyw, cmd, base, d, f
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = "pythonw.exe"
base = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python"
If fso.FolderExists(base) Then
    Set d = fso.GetFolder(base)
    For Each f In d.SubFolders
        If LCase(Left(f.Name, 7)) = "python3" Then
            If fso.FileExists(f.Path & "\pythonw.exe") Then pyw = f.Path & "\pythonw.exe"
        End If
    Next
End If
cmd = """" & pyw & """ """ & here & "\deskclock.py"""
sh.CurrentDirectory = here
sh.Run cmd, 0, False
