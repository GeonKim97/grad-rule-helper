' 수원대학교 대학원 학사·입학 AI 어시스턴스 원클릭 실행기
' 바탕화면 바로가기를 더블클릭하면 검은 창 없이 앱을 실행하고 전용 창으로 열어 줍니다.
Option Explicit

Dim fso, shell, appDir, pythonExe, url, http, isRunning, i, edgePath, chromePath

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

appDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonExe = appDir & "\.venv\Scripts\python.exe"
url = "http://127.0.0.1:8000"

Function CheckServer(targetUrl)
    On Error Resume Next
    Set http = CreateObject("MSXML2.XMLHTTP")
    http.Open "GET", targetUrl & "/api/auth/status", False
    http.Send
    If Err.Number = 0 And http.Status = 200 Then
        CheckServer = True
    Else
        CheckServer = False
    End If
    On Error GoTo 0
End Function

isRunning = CheckServer(url)

If Not isRunning Then
    If Not fso.FileExists(pythonExe) Then
        MsgBox "가상환경(.venv)을 찾지 못했습니다. 작업 폴더를 확인해 주세요.", vbExclamation, "대학원 학사·입학 AI 어시스턴스"
        WScript.Quit 1
    End If
    shell.CurrentDirectory = appDir
    ' 백그라운드(창 숨김=0)로 FastAPI 서버 실행
    shell.Run """" & pythonExe & """ -m uvicorn app:app --host 127.0.0.1 --port 8000", 0, False

    ' 서버가 준비될 때까지 최대 10초 대기
    For i = 1 To 20
        WScript.Sleep 500
        If CheckServer(url) Then Exit For
    Next
End If

' Edge 또는 Chrome 앱 모드(--app)로 깔끔하게 단독 앱 창으로 열기
edgePath = "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
If Not fso.FileExists(edgePath) Then
    edgePath = "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
End If
chromePath = "C:\Program Files\Google\Chrome\Application\chrome.exe"
If Not fso.FileExists(chromePath) Then
    chromePath = "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
End If

If fso.FileExists(edgePath) Then
    shell.Run """" & edgePath & """ --app=" & url, 1, False
ElseIf fso.FileExists(chromePath) Then
    shell.Run """" & chromePath & """ --app=" & url, 1, False
Else
    shell.Run url, 1, False
End If
