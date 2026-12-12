# トップページの OGP 画像（1200×630）を描く。配色は画面と同じ（背景 #edf4f8・主色 #0e6a6f）。実行：powershell -File tools/og/draw.ps1
Add-Type -AssemblyName System.Drawing
$W = 1200; $H = 630
$bmp = New-Object System.Drawing.Bitmap $W, $H
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = 'AntiAlias'; $g.TextRenderingHint = 'AntiAliasGridFit'
function C($hex) { [System.Drawing.ColorTranslator]::FromHtml($hex) }
function B($hex) { New-Object System.Drawing.SolidBrush (C $hex) }
$fam = 'Yu Gothic UI'
function F($size, $bold) { New-Object System.Drawing.Font($fam, $size, $(if ($bold) { [System.Drawing.FontStyle]::Bold } else { [System.Drawing.FontStyle]::Regular }), [System.Drawing.GraphicsUnit]::Pixel) }
function RR($x, $y, $w, $h, $r) {
  $p = New-Object System.Drawing.Drawing2D.GraphicsPath
  $p.AddArc($x, $y, $r * 2, $r * 2, 180, 90); $p.AddArc($x + $w - $r * 2, $y, $r * 2, $r * 2, 270, 90)
  $p.AddArc($x + $w - $r * 2, $y + $h - $r * 2, $r * 2, $r * 2, 0, 90); $p.AddArc($x, $y + $h - $r * 2, $r * 2, $r * 2, 90, 90)
  $p.CloseFigure(); return $p
}
$g.Clear((C '#edf4f8'))
$g.DrawString('みまチェ｜見舞金チェッカー', (F 34 $true), (B '#0e6a6f'), 64, 52)
$g.DrawString('使っているサービスの、', (F 58 $true), (B '#12343b'), 60, 112)
$g.DrawString('漏えいと補償の公式発表を LINE で。', (F 58 $true), (B '#12343b'), 60, 186)
$g.DrawString('登録したサービスの公式発表を、内容と出典のリンクでお知らせします', (F 28 $false), (B '#4a6268'), 66, 272)
# 見本のカード（1行＝1社・状態の札）
$g.FillPath((B '#ffffff'), (RR 60 336 1080 220 28))
$g.FillRectangle((B '#0e6a6f'), 92, 360, 1016, 5)
$rows = @(@('サンプル証券（見本）', '各社が公表している額：2,000円相当', '期限 1月31日', '#f3c14b', '#3a2a00', 'clock'),
          @('サンプル通販（見本）', '見舞金は検討中との公式発表', '検討中', '#8a5a00', '#ffffff', 'tri'))
$y = 380
foreach ($r in $rows) {
  $g.DrawString($r[0], (F 32 $true), (B '#12343b'), 92, $y)
  $g.DrawString($r[1], (F 24 $false), (B '#4a6268'), 94, $y + 44)
  $lw = $g.MeasureString($r[2], (F 26 $true)).Width
  $x0 = 1108 - $lw - 60
  $g.FillPath((B $r[3]), (RR $x0 ($y + 4) ($lw + 60) 44 10))
  $pen = New-Object System.Drawing.Pen (C $r[4]), 3
  if ($r[5] -eq 'clock') { $g.DrawEllipse($pen, $x0 + 14, $y + 16, 20, 20); $g.DrawLine($pen, $x0 + 24, $y + 26, $x0 + 24, $y + 19); $g.DrawLine($pen, $x0 + 24, $y + 26, $x0 + 30, $y + 26) }
  else { $pts = @((New-Object System.Drawing.PointF(($x0 + 24), ($y + 15))), (New-Object System.Drawing.PointF(($x0 + 13), ($y + 36))), (New-Object System.Drawing.PointF(($x0 + 35), ($y + 36)))); $g.FillPolygon((B $r[4]), $pts) }
  $g.DrawString($r[2], (F 26 $true), (B $r[4]), $x0 + 42, $y + 8)
  $y += 84
  if ($y -lt 540) { $g.DrawLine((New-Object System.Drawing.Pen (C '#c7d8de'), 2), 92, $y - 4, 1108, $y - 4) }
}
$g.DrawString('対象になるかどうかや手続きは、各社の公式の案内で確認できます。', (F 24 $false), (B '#4a6268'), 64, 576)
$out = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'docs\assets\og.png'
$bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Output "saved $out"
