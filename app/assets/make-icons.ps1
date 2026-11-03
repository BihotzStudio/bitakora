# Renders icon.svg's shapes into icon.png (256 px), tray.png (32 px) and a multi-size icon.ico for Windows.
# Re-run after changing the logo (keep the drawing below in sync with icon.svg).
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing
$dir = $PSScriptRoot

function Draw-Logo([int]$size) {
    $bmp = New-Object System.Drawing.Bitmap $size, $size
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = 'AntiAlias'
    $g.PixelOffsetMode = 'HighQuality'
    $k = $size / 64.0
    $g.ScaleTransform($k, $k)
    $green = [System.Drawing.Color]::FromArgb(74, 124, 89)
    $white = [System.Drawing.Color]::White
    # Rounded square (rx 14).
    $r = 14; $d = 2 * $r
    $p = New-Object System.Drawing.Drawing2D.GraphicsPath
    $p.AddArc(0, 0, $d, $d, 180, 90); $p.AddArc(64 - $d, 0, $d, $d, 270, 90)
    $p.AddArc(64 - $d, 64 - $d, $d, $d, 0, 90); $p.AddArc(0, 64 - $d, $d, $d, 90, 90); $p.CloseFigure()
    $g.FillPath((New-Object System.Drawing.SolidBrush $green), $p)
    # Ring.
    $g.DrawEllipse((New-Object System.Drawing.Pen $white, 5), 14, 14, 36, 36)
    # Voice wave.
    $pen = New-Object System.Drawing.Pen $white, 4
    $pen.StartCap = 'Round'; $pen.EndCap = 'Round'
    foreach ($l in @(@(23, 29, 35), @(29, 24, 40), @(35, 27, 37), @(41, 30, 34))) { $g.DrawLine($pen, $l[0], $l[1], $l[0], $l[2]) }
    # Listening light.
    $g.FillEllipse((New-Object System.Drawing.SolidBrush ([System.Drawing.Color]::FromArgb(230, 239, 231))), 42, 12, 10, 10)
    $g.Dispose()
    return $bmp
}

function Png-Bytes($bmp) {
    $ms = New-Object System.IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    return , $ms.ToArray()
}

(Draw-Logo 256).Save((Join-Path $dir "icon.png"), [System.Drawing.Imaging.ImageFormat]::Png)
(Draw-Logo 32).Save((Join-Path $dir "tray.png"), [System.Drawing.Imaging.ImageFormat]::Png)

# ICO with PNG-encoded entries, each size drawn natively so small icons stay sharp.
$sizes = 16, 24, 32, 48, 64, 128, 256
$images = @($sizes | ForEach-Object { , (Png-Bytes (Draw-Logo $_)) })
$fs = [System.IO.File]::Create((Join-Path $dir "icon.ico"))
$w = New-Object System.IO.BinaryWriter $fs
$w.Write([UInt16]0); $w.Write([UInt16]1); $w.Write([UInt16]$sizes.Count)
$offset = 6 + 16 * $sizes.Count
for ($i = 0; $i -lt $sizes.Count; $i++) {
    $s = $sizes[$i]; $b = $images[$i]
    $dim = if ($s -ge 256) { 0 } else { $s }
    $w.Write([byte]$dim); $w.Write([byte]$dim); $w.Write([byte]0); $w.Write([byte]0)
    $w.Write([UInt16]1); $w.Write([UInt16]32); $w.Write([UInt32]$b.Length); $w.Write([UInt32]$offset)
    $offset += $b.Length
}
foreach ($b in $images) { $w.Write($b) }
$w.Close()
Write-Host "Iconos generados en $dir"
