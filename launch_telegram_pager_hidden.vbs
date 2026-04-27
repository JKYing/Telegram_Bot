Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
Set wmi = GetObject("winmgmts:\\.\root\cimv2")

For Each process In wmi.ExecQuery("Select CommandLine from Win32_Process Where Name='python.exe' or Name='pythonw.exe'")
  If Not IsNull(process.CommandLine) Then
    If InStr(LCase(process.CommandLine), "telegram_pager_bot.py") > 0 Then
      WScript.Quit 0
    End If
  End If
Next

pythonwPath = "C:\Python312\pythonw.exe"
If fso.FileExists(pythonwPath) Then
  shell.Run "powershell -NoProfile -WindowStyle Hidden -Command ""Start-Process -FilePath 'C:\Python312\pythonw.exe' -ArgumentList 'telegram_pager_bot.py' -WorkingDirectory 'D:\New project'""", 0, False
Else
  shell.Run "cmd /c cd /d ""D:\New project"" && python telegram_pager_bot.py", 0, False
End If
