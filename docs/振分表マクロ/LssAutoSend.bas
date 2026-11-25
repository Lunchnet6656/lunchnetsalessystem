Attribute VB_Name = "LssAutoSend"
'振分表の持参数をLSS（salesアプリ）へ送る。最終決定のあとに[確定送信]ボタンを1回だけ押す。
'仮の数字は送らない（保存では送らない）。押し忘れは19:30にアプリからLINEで知らせる。
'送れたら振分表をB4で印刷するか聞く（送れなかったときは印刷しない＝紙とアプリの数字を必ず一致させる）。
'第7版（2026-11-25）：メニューの1段下の行に「大2」等（一体型の大盛り）があれば、「No.大」の行で一緒に送る。
Option Explicit

Private Const API_URL As String = "https://www.lunchnetsalessystem.com/api/item-quantity/"
Private Const DRAFT_URL As String = "https://www.lunchnetsalessystem.com/api/draft-quantity/"
Private Const SETTING_ROW As Long = 36
Private Const LSS_FOLDER As String = "\\192.168.111.250\Data\共有\◇LSS関係\"
Private Const TOKEN_FILE As String = "lss_token.txt"
Private Const OMORI_ROW As Long = 41
Private Const OMORI_NO As Long = 11
Private Const MSG_TITLE As String = "持参数の確定"
Private Const TEMP_PREFIX As String = "臨時:"  '店舗名変換に無い列（その日だけの列）の印。アプリはその日の画面にだけ出す

'エラーが出たときに「どこで止まったか」を表示するため
Private stepName As String

'[確定送信]ボタン（旧[データ変換]ボタン）から呼ぶ。ボタンの登録先はそのままでよいよう名前を引き継ぐ
Public Sub データアップロード用変換()
    Dim wsSource As Worksheet
    Dim targetDate As Date
    Dim problems As String
    Dim filePath As String
    Dim token As String
    Dim message As String

    On Error GoTo ErrHandler
    Set wsSource = ThisWorkbook.Sheets("振分表")
    If Not IsDate(wsSource.Range("AP1").Value) Then
        MsgBox "振分表のAP1に日付が入っていません。", vbExclamation, MSG_TITLE
        Exit Sub
    End If
    targetDate = wsSource.Range("AP1").Value

    If MsgBox(Format(targetDate, "m/d(aaa)") & " 分の持参数を確定してアプリに送ります。" & vbCrLf & _
              "よろしいですか？", vbYesNo + vbQuestion, MSG_TITLE) = vbNo Then Exit Sub

    stepName = "空白チェック"
    problems = 空白チェック(wsSource)
    If problems <> "" Then
        MsgBox "送りませんでした（印刷もしていません）。" & vbCrLf & _
               "空白のセルがあると、数字が隣の店にズレて登録されてしまうためです。" & vbCrLf & vbCrLf & _
               problems & vbCrLf & "0 を入れてから、もう一度[確定送信]を押してください。", vbExclamation, MSG_TITLE
        Exit Sub
    End If

    stepName = "合言葉の読み込み"
    token = 合言葉を読む()
    If token = "" Then
        MsgBox "送れませんでした（印刷もしていません）。" & vbCrLf & _
               "合言葉ファイルが見つかりません：" & vbCrLf & LSS_FOLDER & TOKEN_FILE, vbExclamation, MSG_TITLE
        Exit Sub
    End If

    Application.StatusBar = "持参数をアプリに送っています…"
    stepName = "送信ファイルの作成"
    filePath = 送信ファイル作成(wsSource, targetDate)

    stepName = "アプリへの送信"
    If 送信(filePath, token, message) Then
        Application.StatusBar = False
        If MsgBox(message & vbCrLf & vbCrLf & "振分表をB4で印刷しますか？", vbYesNo + vbQuestion + vbDefaultButton1, MSG_TITLE) = vbYes Then
            Application.StatusBar = "振分表を印刷しています…"
            '送信は済んでいるので、印刷の失敗で「送れませんでした」と出さない
            On Error Resume Next
            wsSource.PrintOut
            If Err.Number <> 0 Then MsgBox "持参数は登録できています。印刷だけ失敗しました：" & Err.Description, vbExclamation, MSG_TITLE
            On Error GoTo 0
            Application.StatusBar = False
        End If
    Else
        Application.StatusBar = False
        MsgBox message & vbCrLf & vbCrLf & "（印刷はしていません）", vbExclamation, MSG_TITLE
    End If
    Exit Sub

ErrHandler:
    Application.StatusBar = False
    Application.EnableEvents = True
    Application.DisplayAlerts = True
    Application.ScreenUpdating = True
    MsgBox "送れませんでした（印刷もしていません）。" & vbCrLf & _
           "止まった所: " & stepName & vbCrLf & "内容: " & Err.Description & "（" & Err.Number & "）" & vbCrLf & vbCrLf & _
           "急ぐときはLSSの画面からアップロードしてください。", vbExclamation, MSG_TITLE
End Sub

'[下書き記録]ボタンから呼ぶ。D-2に入れた36行目（店ごとの数）を、予測と比べるための下書きとして送る。
'アプリの持参数・出店状況・19:30の通知には使われない（確定はこれまでどおり[確定送信]）。
Public Sub 下書き記録()
    Dim wsSource As Worksheet
    Dim conv As Object
    Dim cols As Collection
    Dim c As Variant
    Dim targetDate As Date
    Dim lines As String
    Dim qty As Variant
    Dim token As String
    Dim message As String

    On Error GoTo ErrHandler
    Set wsSource = ThisWorkbook.Sheets("振分表")
    If Not IsDate(wsSource.Range("AP1").Value) Then
        MsgBox "振分表のAP1に日付が入っていません。", vbExclamation, "下書き記録"
        Exit Sub
    End If
    targetDate = wsSource.Range("AP1").Value

    token = 合言葉を読む()
    If token = "" Then
        MsgBox "合言葉ファイルが見つかりません：" & vbCrLf & LSS_FOLDER & TOKEN_FILE, vbExclamation, "下書き記録"
        Exit Sub
    End If

    Set conv = 店舗名変換を読む()
    Set cols = 送信列(wsSource, conv)
    lines = Format(targetDate, "yyyymmdd") & vbLf
    For Each c In cols
        qty = wsSource.Cells(SETTING_ROW, c).Value
        If Not IsNumeric(qty) Or Trim(CStr(qty)) = "" Then qty = 0
        lines = lines & conv(CStr(wsSource.Cells(7, c).Value)) & vbTab & CLng(qty) & vbLf
    Next c

    If 文字を送る(DRAFT_URL, lines, token, message) Then
        MsgBox message, vbInformation, "下書き記録"
    Else
        MsgBox message, vbExclamation, "下書き記録"
    End If
    Exit Sub

ErrHandler:
    MsgBox "下書きを記録できませんでした。" & vbCrLf & "内容: " & Err.Description & "（" & Err.Number & "）", vbExclamation, "下書き記録"
End Sub

Private Function 文字を送る(ByVal url As String, ByVal bodyText As String, ByVal token As String, ByRef message As String) As Boolean
    Dim stm As Object
    Dim body As Variant
    Dim http As Object

    'UTF-8のバイト列にする（先頭のBOM 3バイトは送らない）
    Set stm = CreateObject("ADODB.Stream")
    stm.Type = 2
    stm.Charset = "utf-8"
    stm.Open
    stm.WriteText bodyText
    stm.Position = 0
    stm.Type = 1
    stm.Position = 3
    body = stm.Read
    stm.Close

    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
    On Error GoTo NetError
    http.setTimeouts 5000, 5000, 15000, 30000
    http.Open "POST", url, False
    http.setRequestHeader "Authorization", "Bearer " & token
    http.setRequestHeader "Content-Type", "bodyText/plain; charset=utf-8"
    http.send body
    On Error GoTo 0

    message = 返事の文(http)
    If message = "" Then message = "アプリから想定外の返事がありました（" & http.Status & "）"
    文字を送る = (http.Status = 200)
    Exit Function

NetError:
    message = "アプリに送れませんでした（インターネットの接続か、合言葉ファイルの中身を確認してください）。" & vbCrLf & "内容: " & Err.Description & "（" & Err.Number & "）"
    文字を送る = False
End Function

'販売場所の列（店舗名変換にある店）で、メニュー行・大盛り行に空白がないか
'臨時の列（学園1・コネクト等。店舗名変換に無い列）は空白＝0なので見ない
Private Function 空白チェック(ws As Worksheet) As String
    Dim conv As Object
    Dim cols As Collection
    Dim r As Variant
    Dim c As Variant
    Dim result As String

    Set conv = 店舗名変換を読む()
    Set cols = 送信列(ws, conv)
    For Each r In 送信行(ws)
        For Each c In cols
            If conv.Exists(CStr(ws.Cells(7, c).Value)) And Trim(CStr(ws.Cells(r, c).Value)) = "" Then
                result = result & "・" & 行の名前(ws, CLng(r)) & " の「" & ws.Cells(7, c).Value & "」" & vbCrLf
            End If
        Next c
    Next r
    空白チェック = result
End Function

Private Function 行の名前(ws As Worksheet, ByVal r As Long) As String
    If r = OMORI_ROW Then
        行の名前 = "大盛りご飯の数"
    Else
        行の名前 = "No." & ws.Cells(r, 1).Value & " " & ws.Cells(r, 2).Value
    End If
End Function

'これまでの[データ変換]と同じ形のxlsxを作る（シート名=日付、A=対象wk、B=No.、C～=店）
Private Function 送信ファイル作成(ws As Worksheet, ByVal targetDate As Date) As String
    Dim conv As Object
    Dim cols As Collection
    Dim newBook As Workbook
    Dim sh As Worksheet
    Dim outRow As Long
    Dim outCol As Long
    Dim r As Variant
    Dim c As Variant
    Dim folder As String
    Dim outPath As String

    Set conv = 店舗名変換を読む()
    Set cols = 送信列(ws, conv)

    Application.ScreenUpdating = False
    Application.EnableEvents = False
    Set newBook = Workbooks.Add
    Set sh = newBook.Sheets(1)
    sh.Name = Format(targetDate, "yyyymmdd")
    sh.Cells(1, 1).Value = "対象wk"
    sh.Cells(1, 2).Value = "No."
    outCol = 3
    For Each c In cols
        sh.Cells(1, outCol).Value = 送る名前(ws, c, conv)
        outCol = outCol + 1
    Next c

    outRow = 2
    For Each r In 送信行(ws)
        sh.Cells(outRow, 1).Value = ThisWorkbook.Sheets(2).Name
        If r = OMORI_ROW Then
            sh.Cells(outRow, 2).Value = OMORI_NO
        Else
            sh.Cells(outRow, 2).Value = ws.Cells(r, 1).Value
        End If
        outCol = 3
        For Each c In cols
            If Not conv.Exists(CStr(ws.Cells(7, c).Value)) And Trim(CStr(ws.Cells(r, c).Value)) = "" Then
                sh.Cells(outRow, outCol).Value = 0  '臨時の列の空白は0
            Else
                sh.Cells(outRow, outCol).Value = ws.Cells(r, c).Value
            End If
            outCol = outCol + 1
        Next c
        outRow = outRow + 1
        '一体型（チャーハン等）は1段下の行に店ごとの大盛り（大2）が書いてある。あればB列「10大」の行で送る（アプリは持参数の内数として表示）
        If r <> OMORI_ROW Then
            If 大盛り行あり(ws, CLng(r) + 1, cols) Then
                sh.Cells(outRow, 1).Value = ThisWorkbook.Sheets(2).Name
                sh.Cells(outRow, 2).Value = CStr(ws.Cells(r, 1).Value) & "大"
                outCol = 3
                For Each c In cols
                    sh.Cells(outRow, outCol).Value = 大盛りの文字(ws.Cells(CLng(r) + 1, c).Value)
                    outCol = outCol + 1
                Next c
                outRow = outRow + 1
            End If
        End If
    Next r

    'NASに控えを残す（つながらないときはPCの一時フォルダ）
    folder = LSS_FOLDER
    If Dir(folder, vbDirectory) = "" Then folder = Environ("TEMP") & "\"
    outPath = folder & "振分け設定データアップロード用" & Format(targetDate, "yyyymmdd") & ".xlsx"
    Application.DisplayAlerts = False
    newBook.SaveAs Filename:=outPath, FileFormat:=xlOpenXMLWorkbook
    newBook.Close SaveChanges:=False
    Application.DisplayAlerts = True
    Application.EnableEvents = True
    Application.ScreenUpdating = True
    送信ファイル作成 = outPath
End Function

'メニューの1段下の行（A列は空）に「大」の入ったマスが1つでもあれば大盛りの行。容器の種類では判定しない（書いてあれば送る）
Private Function 大盛り行あり(ws As Worksheet, ByVal r As Long, cols As Collection) As Boolean
    Dim c As Variant
    Dim v As Variant

    If Trim(CStr(ws.Cells(r, 1).Value)) <> "" Then Exit Function
    For Each c In cols
        v = ws.Cells(r, c).Value
        If Not IsError(v) Then
            If InStr(CStr(v), "大") > 0 Then
                大盛り行あり = True
                Exit Function
            End If
        End If
    Next c
End Function

'マスの文字をそのまま送る（「大2」→アプリで2・空や「大」の無いマスは0）。エラー値は空にする
Private Function 大盛りの文字(ByVal v As Variant) As String
    If IsError(v) Then Exit Function
    大盛りの文字 = CStr(v)
End Function

'店舗名変換にある店は変換先の名前、無い列（臨時の列）は「臨時:」＋7行目の名前で送る
Private Function 送る名前(ws As Worksheet, ByVal c As Long, conv As Object) As String
    Dim storeName As String
    storeName = CStr(ws.Cells(7, c).Value)
    If conv.Exists(storeName) Then
        送る名前 = conv(storeName)
    Else
        送る名前 = TEMP_PREFIX & storeName
    End If
End Function

'7行目の名前を左から見て、名前のある列すべて。「店」の列で終わり
'店舗名変換に無い列（学園1・コネクト等）は臨時の列として送る（アプリに登録不要・その日の画面にだけ出る）。
'店舗名変換にある列は、アプリの販売場所か［振分設定］の項目に同じ名前が無いと1件も保存されない
Private Function 送信列(ws As Worksheet, conv As Object) As Collection
    Dim cols As New Collection
    Dim lastCol As Long
    Dim col As Long
    Dim storeName As String

    lastCol = ws.Cells(7, ws.Columns.Count).End(xlToLeft).Column
    For col = 3 To lastCol
        storeName = CStr(ws.Cells(7, col).Value)
        If storeName <> "" Then
            cols.Add col
            If InStr(storeName, "店") > 0 Then Exit For
        End If
    Next col
    Set 送信列 = cols
End Function

'A列が1～10のメニュー行＋大盛りご飯の行
Private Function 送信行(ws As Worksheet) As Collection
    Dim targetRows As New Collection
    Dim cell As Range

    For Each cell In ws.Range("A8:A35")
        If IsNumeric(cell.Value) And Not IsEmpty(cell.Value) Then
            If cell.Value >= 1 And cell.Value <= 10 Then targetRows.Add cell.Row
        End If
    Next cell
    targetRows.Add OMORI_ROW
    Set 送信行 = targetRows
End Function

Private Function 店舗名変換を読む() As Object
    Dim conv As Object
    Dim ws As Worksheet
    Dim r As Long

    Set conv = CreateObject("Scripting.Dictionary")
    Set ws = ThisWorkbook.Sheets("店舗名変換")
    r = 2
    Do While ws.Cells(r, 1).Value <> ""
        conv(CStr(ws.Cells(r, 1).Value)) = ws.Cells(r, 2).Value
        r = r + 1
    Loop
    Set 店舗名変換を読む = conv
End Function

Private Function 合言葉を読む() As String
    '合言葉は英数字と - _ だけ。メモ帳やクラウド経由で付く見えない文字（BOM・改行・全角空白）を落とす。
    'ヘッダーに見えない文字が混じると「パラメーターが間違っています」で送信前に止まるため
    Dim stm As Object
    Dim raw As String
    Dim i As Long
    Dim ch As String
    Dim result As String

    If Dir(LSS_FOLDER & TOKEN_FILE) = "" Then Exit Function
    Set stm = CreateObject("ADODB.Stream")
    stm.Type = 2
    stm.Charset = "utf-8"
    stm.Open
    stm.LoadFromFile LSS_FOLDER & TOKEN_FILE
    raw = stm.ReadText
    stm.Close
    For i = 1 To Len(raw)
        ch = Mid(raw, i, 1)
        If ch Like "[A-Za-z0-9_-]" Then result = result & ch
    Next i
    合言葉を読む = result
End Function

Private Function 送信(ByVal xlsxPath As String, ByVal token As String, ByRef message As String) As Boolean
    Dim stm As Object
    'Byte() 型のまま send に渡すと「パラメーターが間違っています」になる。Variant で渡す
    Dim body As Variant
    Dim http As Object

    Set stm = CreateObject("ADODB.Stream")
    stm.Type = 1
    stm.Open
    stm.LoadFromFile xlsxPath
    body = stm.Read
    stm.Close

    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
    On Error GoTo NetError
    http.setTimeouts 5000, 5000, 15000, 30000
    http.Open "POST", API_URL, False
    http.setRequestHeader "Authorization", "Bearer " & token
    http.setRequestHeader "Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    http.send body
    On Error GoTo 0

    message = 返事の文(http)
    If message = "" Then message = "アプリから想定外の返事がありました（" & http.Status & "）"
    送信 = (http.Status = 200)
    Exit Function

NetError:
    message = "持参数をアプリに送れませんでした（インターネットの接続か、合言葉ファイルの中身を確認してください）。" & vbCrLf & "内容: " & Err.Description & "（" & Err.Number & "）"
    送信 = False
End Function

'返事のJSONから message だけ取り出す（UTF-8で読む）
Private Function 返事の文(http As Object) As String
    Dim stm As Object
    Dim respText As String
    Dim p As Long
    Dim q As Long

    Set stm = CreateObject("ADODB.Stream")
    stm.Type = 1
    stm.Open
    stm.Write http.responseBody
    stm.Position = 0
    stm.Type = 2
    stm.Charset = "utf-8"
    respText = stm.ReadText
    stm.Close

    p = InStr(respText, """message"": """)
    If p = 0 Then Exit Function
    p = p + Len("""message"": """)
    q = p
    Do While q <= Len(respText)
        If Mid(respText, q, 1) = """" And Mid(respText, q - 1, 1) <> "\" Then Exit Do
        q = q + 1
    Loop
    respText = Mid(respText, p, q - p)
    respText = Replace(respText, "\n", vbCrLf)
    respText = Replace(respText, "\""", """")
    返事の文 = respText
End Function
