#!/bin/bash
# 打成 ipa 并输出摘要
set -euo pipefail
APP=$(ls -d work/x/Payload/*.app | head -1)
BID=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Info.plist")
VER=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Info.plist" 2>/dev/null || echo 1.0)
BN=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$APP/Info.plist" 2>/dev/null || echo 1)

rm -rf work/out && mkdir -p work/out/Payload
cp -R "$APP" work/out/Payload/
NAME="${BID// /_}_${VER}.ipa"
( cd work/out && zip -qry "$GITHUB_WORKSPACE/work/$NAME" Payload )

{
  echo "- bundle_id: \`$BID\`"
  echo "- version: $VER ($BN)"
  echo "- 签名: ${SIGN:-adhoc}"
  echo "- 文件: \`$NAME\`  $(du -h "work/$NAME" | cut -f1)"
} | tee work/result-info.txt
