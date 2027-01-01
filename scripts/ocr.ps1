# Windows PowerShell 5.1, in-memory Gray8 pixels over stdin.
param([int]$Width, [int]$Height)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]
$language = [Windows.Globalization.Language]::new('zh-Hans-CN')
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
if (!$engine) { throw 'Windows Simplified Chinese OCR is missing.' }
$buffer = [byte[]]::new($Width * $Height)
$inputStream = [Console]::OpenStandardInput()
$offset = 0
while ($offset -lt $buffer.Length) {
    $count = $inputStream.Read($buffer,$offset,($buffer.Length-$offset))
    if (!$count) { throw 'Truncated OCR input.' }
    $offset += $count
}
$bitmap = [Windows.Graphics.Imaging.SoftwareBitmap]::CreateCopyFromBuffer(
    [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($buffer),
    [Windows.Graphics.Imaging.BitmapPixelFormat]::Gray8, $Width, $Height)
try {
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Length -eq 1 -and $_.GetGenericArguments().Length -eq 1
    } | Select-Object -First 1
    $task = $method.MakeGenericMethod([Windows.Media.Ocr.OcrResult]).Invoke($null,@($engine.RecognizeAsync($bitmap)))
    $result = $task.GetAwaiter().GetResult()
    foreach ($line in $result.Lines) { [Console]::WriteLine($line.Text) }
} finally { $bitmap.Dispose() }
