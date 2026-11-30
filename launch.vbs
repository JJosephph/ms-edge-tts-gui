Option Explicit

Dim shell, fso, baseDir, pythonw, appPath, exePath
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = fso.BuildPath(baseDir, ".venv\Scripts\pythonw.exe")
appPath = fso.BuildPath(baseDir, "app.py")
exePath = fso.BuildPath(baseDir, "dist\EdgeTTSGui\EdgeTTSGui.exe")

shell.CurrentDirectory = baseDir

If fso.FileExists(pythonw) And fso.FileExists(appPath) Then
    shell.Run """" & pythonw & """ """ & appPath & """", 0, False
ElseIf fso.FileExists(exePath) Then
    shell.Run """" & exePath & """", 1, False
Else
    MsgBox "找不到可启动的程序。请先运行 run.bat 完成首次安装，或使用安装版。", _
        vbExclamation, "Edge TTS 语音合成助手"
End If
