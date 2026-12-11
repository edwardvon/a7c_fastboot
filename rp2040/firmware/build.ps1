# 构建 RP2040 桥接固件（Windows / PowerShell 5+，不依赖 make）。
#
#   .\build.ps1                         host 版（开漏 carrier），产物 a7c_uart_boot_host.uf2
#   .\build.ps1 -Onboard                无主机自动注入（开漏 + 内嵌载荷），产物 a7c_uart_boot_onboard.uf2
#   .\build.ps1 -Onboard -Port COM4     编译后直接烧写
#
# carrier 必须是开漏：推挽时相机没法把数据线拉低，自动注入的触发条件
# 永远不会出现。要推挽波形请走 make（DEFINES 为空）。
#
# arduino-cli 1.x 要求 sketch 目录名与主 .ino 同名，源码又在 firmware\ 里，
# 所以先把构建输入暂存到 build_sketch\a7c_uart_boot\，再从那里编译。
param(
  [switch]$Onboard,
  [string]$Port
)

$ErrorActionPreference = 'Stop'
Set-Location -Path $PSScriptRoot

$Fqbn  = 'rp2040:rp2040:waveshare_rp2040_zero'
$Name  = 'a7c_uart_boot'
$Stage = Join-Path 'build_sketch' $Name
$Build = 'build'
if ($Onboard) { $Build = 'build_onboard' }

if ($Onboard) {
  $stale = $true
  if (Test-Path 'onboard_blob.h') {
    $stale = (Get-Item 'onboard_blob.h').LastWriteTime -lt
             (Get-Item '..\..\out\payload_w.a3').LastWriteTime
  }
  if ($stale) {
    Write-Host '[build] 重新生成 onboard_blob.h'
    python ..\..\tools\gen_onboard_blob.py
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  }
}

New-Item -ItemType Directory -Force -Path $Stage | Out-Null
Copy-Item "$Name.ino", 'a7c_serialboot.pio.h', 'ws2812.pio.h' -Destination $Stage -Force
if ($Onboard) {
  Copy-Item 'onboard_blob.h' -Destination $Stage -Force
} else {
  Remove-Item (Join-Path $Stage 'onboard_blob.h') -ErrorAction SilentlyContinue
}

if ($Onboard) { $flags = '-DOPEN_DRAIN -DONBOARD' } else { $flags = '-DOPEN_DRAIN' }
arduino-cli compile --fqbn $Fqbn --build-path $Build `
  --build-property "compiler.cpp.extra_flags=$flags" $Stage
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# 两个版本都叫 a7c_uart_boot.ino.uf2，容易混；按版本再存一份区分好的名字
$variant = 'host'
if ($Onboard) { $variant = 'onboard' }
$uf2 = Join-Path $Build "${Name}_$variant.uf2"
Copy-Item (Join-Path $Build "$Name.ino.uf2") $uf2 -Force
Write-Host "[build] $variant 版固件: $uf2"

if ($Port) {
  arduino-cli upload --fqbn $Fqbn --port $Port --input-dir $Build $Stage
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
