# リッチメニューの画像案（2500×1686・4分割：受付中／サービス／プラン／解約）を PNG で作る
# 使い方（Windows PowerShell）：  powershell -ExecutionPolicy Bypass -File tools\richmenu\draw.ps1
# 出力：tools\richmenu\richmenu.png（LINE の上限 1MB 未満）。LINE への反映は .github/workflows/richmenu.yml（手動実行）で行う
Add-Type -AssemblyName System.Drawing

$W = 2500; $H = 1686; $CW = $W / 2; $CH = $H / 2
$out = Join-Path $PSScriptRoot "richmenu.png"
$bmp = New-Object System.Drawing.Bitmap($W, $H)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit

function C([string]$hex) { [System.Drawing.ColorTranslator]::FromHtml($hex) }
$green = C "#1f6f5c"; $deep = C "#16302a"; $paper = C "#f6f8f7"; $line = C "#d9e1df"; $mint = C "#e7f1ee"; $muted = C "#4d615c"
$fontName = "Yu Gothic UI"
if (-not ([System.Drawing.FontFamily]::Families | Where-Object { $_.Name -eq $fontName })) { $fontName = "Meiryo" }
$titleFont = New-Object System.Drawing.Font($fontName, 104, [System.Drawing.FontStyle]::Bold, [System.Drawing.GraphicsUnit]::Pixel)
$subFont = New-Object System.Drawing.Font($fontName, 50, [System.Drawing.FontStyle]::Regular, [System.Drawing.GraphicsUnit]::Pixel)
$center = New-Object System.Drawing.StringFormat
$center.Alignment = [System.Drawing.StringAlignment]::Center

$g.Clear($paper)

# 4つの区画：[列, 行, 見出し, 説明, 強調（いちばん使う「受付中」だけ塗る）]
$cells = @(
  @(0, 0, "受付中", "見舞金・補償とあなたの状況", $true),
  @(1, 0, "サービス", "使ったサービスの登録・変更", $false),
  @(0, 1, "プラン", "みまもりプランの内容・申込み", $false),
  @(1, 1, "解約", "解約・お支払い方法の変更", $false)
)

foreach ($c in $cells) {
  $x = $c[0] * $CW; $y = $c[1] * $CH
  $pad = 28
  $rect = New-Object System.Drawing.RectangleF(($x + $pad), ($y + $pad), ($CW - 2 * $pad), ($CH - 2 * $pad))
  $path = New-Object System.Drawing.Drawing2D.GraphicsPath
  $r = 56
  $path.AddArc($rect.X, $rect.Y, $r, $r, 180, 90)
  $path.AddArc($rect.Right - $r, $rect.Y, $r, $r, 270, 90)
  $path.AddArc($rect.Right - $r, $rect.Bottom - $r, $r, $r, 0, 90)
  $path.AddArc($rect.X, $rect.Bottom - $r, $r, $r, 90, 90)
  $path.CloseFigure()
  $fill = if ($c[4]) { $green } else { [System.Drawing.Color]::White }
  $ink = if ($c[4]) { [System.Drawing.Color]::White } else { $deep }
  $sub = if ($c[4]) { C "#d8ece6" } else { $muted }
  $accent = if ($c[4]) { [System.Drawing.Color]::White } else { $green }
  $g.FillPath((New-Object System.Drawing.SolidBrush($fill)), $path)
  if (-not $c[4]) { $g.DrawPath((New-Object System.Drawing.Pen($line, 6)), $path) }

  # 図（線で描く簡単なアイコン）
  $cx = $x + $CW / 2; $cy = $y + 270
  $pen = New-Object System.Drawing.Pen($accent, 22)
  $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round; $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
  $pen.LineJoin = [System.Drawing.Drawing2D.LineJoin]::Round
  switch ($c[2]) {
    "受付中" {   # 封筒（お知らせ）
      $g.DrawRectangle($pen, $cx - 150, $cy - 100, 300, 200)
      $g.DrawLines($pen, [System.Drawing.PointF[]]@((New-Object System.Drawing.PointF(($cx - 150), ($cy - 100))), (New-Object System.Drawing.PointF($cx, ($cy + 10))), (New-Object System.Drawing.PointF(($cx + 150), ($cy - 100)))))
    }
    "サービス" { # チェックつきの一覧
      foreach ($i in 0..2) {
        $yy = $cy - 90 + $i * 90
        $g.DrawLines($pen, [System.Drawing.PointF[]]@((New-Object System.Drawing.PointF(($cx - 150), $yy)), (New-Object System.Drawing.PointF(($cx - 125), ($yy + 25))), (New-Object System.Drawing.PointF(($cx - 80), ($yy - 25)))))
        $g.DrawLine($pen, ($cx - 30), $yy, ($cx + 150), $yy)
      }
    }
    "プラン" {   # 盾（みまもり）
      $g.DrawLines($pen, [System.Drawing.PointF[]]@(
        (New-Object System.Drawing.PointF($cx, ($cy - 130))), (New-Object System.Drawing.PointF(($cx + 130), ($cy - 85))),
        (New-Object System.Drawing.PointF(($cx + 120), ($cy + 20))), (New-Object System.Drawing.PointF($cx, ($cy + 130))),
        (New-Object System.Drawing.PointF(($cx - 120), ($cy + 20))), (New-Object System.Drawing.PointF(($cx - 130), ($cy - 85))),
        (New-Object System.Drawing.PointF($cx, ($cy - 130)))))
      $g.DrawLines($pen, [System.Drawing.PointF[]]@((New-Object System.Drawing.PointF(($cx - 50), $cy)), (New-Object System.Drawing.PointF(($cx - 10), ($cy + 40))), (New-Object System.Drawing.PointF(($cx + 60), ($cy - 40)))))
    }
    "解約" {     # 扉と外向きの矢印
      $g.DrawLines($pen, [System.Drawing.PointF[]]@((New-Object System.Drawing.PointF(($cx + 10), ($cy - 120))), (New-Object System.Drawing.PointF(($cx - 130), ($cy - 120))), (New-Object System.Drawing.PointF(($cx - 130), ($cy + 120))), (New-Object System.Drawing.PointF(($cx + 10), ($cy + 120)))))
      $g.DrawLine($pen, ($cx - 40), $cy, ($cx + 150), $cy)
      $g.DrawLines($pen, [System.Drawing.PointF[]]@((New-Object System.Drawing.PointF(($cx + 90), ($cy - 60))), (New-Object System.Drawing.PointF(($cx + 150), $cy)), (New-Object System.Drawing.PointF(($cx + 90), ($cy + 60)))))
    }
  }
  $g.DrawString($c[2], $titleFont, (New-Object System.Drawing.SolidBrush($ink)), (New-Object System.Drawing.RectangleF($x, ($y + 450), $CW, 140)), $center)
  $g.DrawString($c[3], $subFont, (New-Object System.Drawing.SolidBrush($sub)), (New-Object System.Drawing.RectangleF($x, ($y + 610), $CW, 80)), $center)
}

$bmp.Save($out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
"wrote $out ($((Get-Item $out).Length) bytes)"
