Option Explicit
Dim shell, fs, folder, args, command, i, result
Set shell = CreateObject("WScript.Shell")
Set fs = CreateObject("Scripting.FileSystemObject")
folder = fs.GetParentFolderName(WScript.ScriptFullName)
args = ""
For i = 0 To WScript.Arguments.Count - 1
    args = args & " " & Chr(34) & Replace(WScript.Arguments(i), Chr(34), Chr(34) & Chr(34)) & Chr(34)
Next
command = "pythonw.exe " & Chr(34) & folder & "\launch.py" & Chr(34) & " --background" & args
On Error Resume Next
result = shell.Run(command, 0, False)
If Err.Number <> 0 Then
    Err.Clear
    command = "pyw.exe -3 " & Chr(34) & folder & "\launch.py" & Chr(34) & " --background" & args
    result = shell.Run(command, 0, False)
End If
If Err.Number <> 0 Then
    MsgBox "Python could not be started. Install Python 3.11+ and retry.", 16, "Mcgs Studio"
    WScript.Quit 1
End If
