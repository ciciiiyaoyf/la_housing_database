param(
    [string]$InputPng = $env:HSH_OCR_INPUT_PATH,
    [string]$OutputJson = $env:HSH_OCR_OUTPUT_PATH,
    [string]$LanguageTag = $env:HSH_OCR_LANGUAGE
)
# The Python runner supplies this trusted source as an inline PowerShell command.
# It does not change the machine's execution policy or install recognizers.
$ErrorActionPreference = 'Stop'
if (-not $LanguageTag) { $LanguageTag = 'en-US' }
$started = [DateTime]::UtcNow
$metadata = [ordered]@{
    status = 'unavailable'
    engine = 'Windows.Media.Ocr.OcrEngine'
    engine_version = $null
    requested_language = $LanguageTag
    recognizer_language = $null
    started_at_utc = $started.ToString('o')
    os_version = [Environment]::OSVersion.VersionString
    invocation_method = 'inline_command_no_execution_policy_change'
    text = $null
    lines = @()
}
$stream = $null
$bitmap = $null
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
    $null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
    function Await-WinRt($Operation, [Type]$ResultType) {
        $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
            $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
            $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
        } | Select-Object -First 1
        $task = $method.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
        return $task.GetAwaiter().GetResult()
    }
    $metadata.available_recognizer_languages = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag })
    $metadata.max_image_dimension = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension
    $engineFile = Join-Path $env:SystemRoot 'System32\Windows.Media.Ocr.dll'
    if (Test-Path -LiteralPath $engineFile) { $metadata.engine_version = (Get-Item -LiteralPath $engineFile).VersionInfo.FileVersion }
    $language = [Windows.Globalization.Language]::new($LanguageTag)
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
    if ($null -eq $engine) {
        $metadata.error = 'Requested local OCR recognizer is unavailable.'
    } else {
        $metadata.status = 'failed'
        $inputPath = (Resolve-Path -LiteralPath $InputPng).Path
        $metadata.input_png = $inputPath
        $hashEngine = [Security.Cryptography.SHA256]::Create()
        try {
            $metadata.input_png_sha256 = ([BitConverter]::ToString($hashEngine.ComputeHash([IO.File]::ReadAllBytes($inputPath)))).Replace('-', '').ToLowerInvariant()
        } finally { $hashEngine.Dispose() }
        $file = Await-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($inputPath)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $metadata.pixel_width = $bitmap.PixelWidth
        $metadata.pixel_height = $bitmap.PixelHeight
        $metadata.recognizer_language = $engine.RecognizerLanguage.LanguageTag
        $result = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $metadata.lines = @($result.Lines | ForEach-Object {
            [ordered]@{
                text = $_.Text
                words = @($_.Words | ForEach-Object {
                    [ordered]@{text=$_.Text; x=$_.BoundingRect.X; y=$_.BoundingRect.Y; width=$_.BoundingRect.Width; height=$_.BoundingRect.Height}
                })
            }
        })
        $metadata.text = ($metadata.lines | ForEach-Object { $_.text }) -join "`r`n"
        $metadata.text_angle = $result.TextAngle
        $metadata.status = if ($metadata.text.Trim()) { 'success' } else { 'empty' }
    }
} catch {
    $metadata.error = $_.Exception.ToString()
} finally {
    $metadata.completed_at_utc = [DateTime]::UtcNow.ToString('o')
    $metadata.elapsed_seconds = ([DateTime]::UtcNow - $started).TotalSeconds
    [IO.File]::WriteAllText([IO.Path]::GetFullPath($OutputJson), ($metadata | ConvertTo-Json -Depth 12), [Text.UTF8Encoding]::new($false))
    if ($null -ne $bitmap) { $bitmap.Dispose() }
    if ($null -ne $stream) { $stream.Dispose() }
}
