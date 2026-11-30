# Generates synthetic test samples (16 kHz mono PCM16 WAV) with Windows built-in TTS,
# reading file names + reference text from samples/manifest.json.
# Synthetic speech is clean and easy: use it to sanity-check the pipeline, not to rank models.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$dir = Join-Path $PSScriptRoot '..\samples'
$manifest = Get-Content -Raw -Encoding UTF8 (Join-Path $dir 'manifest.json') | ConvertFrom-Json
$voices = @{ 'en-US' = 'Microsoft Zira Desktop'; 'zh-CN' = 'Microsoft Huihui Desktop' }

foreach ($it in $manifest) {
  if (-not $it.file.StartsWith('tts_')) { continue }
  $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $s.SelectVoice($voices[$it.language])
  $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
  $path = Join-Path $dir $it.file
  $s.SetOutputToWaveFile($path, $fmt)
  $s.Speak($it.reference)
  $s.Dispose()
  Write-Output "wrote $path"
}
