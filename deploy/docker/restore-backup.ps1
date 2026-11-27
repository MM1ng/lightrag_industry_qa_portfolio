param(
  [Parameter(Mandatory)][string]$BackupDirectory,
  [Parameter(Mandatory)][ValidatePattern('^ira-mig-[a-z0-9-]+$')][string]$VolumePrefix
)
$ErrorActionPreference = 'Stop'
$backup = (Resolve-Path -LiteralPath $BackupDirectory).Path
$mapping = [ordered]@{qdrant='qdrant.tar.gz';db='industrial_rag.db';kb='kb.tar.gz';artifacts='artifacts.tar.gz';lightrag='lightrag_storage.tar.gz'}
$targets = @($mapping.Keys | ForEach-Object { "$VolumePrefix-$_" })
if ((docker volume ls --format '{{.Name}}' | Where-Object { $_ -in $targets })) {
  throw "Restore requires new, unused volumes: $VolumePrefix"
}
$manifest = @(Get-Content -LiteralPath (Join-Path $backup 'sha256.json') -Raw | ConvertFrom-Json)
if ($manifest.Count -ne $mapping.Count) { throw 'Backup checksum manifest must contain all five components' }
foreach ($entry in $mapping.GetEnumerator()) {
  $record = @($manifest | Where-Object { $_.File -ceq $entry.Value })
  if ($record.Count -ne 1 -or $record[0].SHA256 -notmatch '^[0-9a-f]{64}$') { throw "Invalid checksum record: $($entry.Value)" }
  $inputFile = Join-Path $backup $entry.Value
  if (-not (Test-Path -LiteralPath $inputFile -PathType Leaf) -or (Get-Item -LiteralPath $inputFile).Length -eq 0) {
    throw "Missing backup component: $($entry.Value)"
  }
  if ((Get-Item -LiteralPath $inputFile).Length -ne $record[0].Bytes -or (Get-FileHash -LiteralPath $inputFile -Algorithm SHA256).Hash -ne $record[0].SHA256) {
    throw "Backup checksum mismatch: $($entry.Value)"
  }
}
foreach ($entry in $mapping.GetEnumerator()) {
  $slot = $entry.Key
  $archive = $entry.Value
  $volume = "$VolumePrefix-$slot"
  docker volume create --label "industrial-rag.migration=$VolumePrefix" $volume | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "Volume creation failed ($volume)" }
  $script = @'
set -eu
test -z "$(ls -A /target)"
if [ "$1" = db ]; then
  cp /backup/industrial_rag.db /target/industrial_rag.db
  cmp /backup/industrial_rag.db /target/industrial_rag.db
else
  tar --sparse -C /target -xzf "/backup/$2"
  tar --sparse -C /target -dzf "/backup/$2"
fi
if [ "$1" != qdrant ]; then chown -R 10001:10001 /target; fi
'@
  docker run --rm --network none --user 0:0 --mount "type=bind,source=$backup,target=/backup,readonly" --mount "type=volume,source=$volume,target=/target" --entrypoint sh ubuntu:24.04 -c ($script.Replace([string][char]13, '')) restore $slot $archive
  if ($LASTEXITCODE -ne 0) { throw "Restore failed ($volume)" }
  "Restored $volume"
}
