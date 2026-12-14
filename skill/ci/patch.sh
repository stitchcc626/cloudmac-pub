#!/bin/bash
# 修改 app：bundle id / 名称 / 版本号 / dylib 注入
set -euo pipefail
APP=$(ls -d work/x/Payload/*.app | head -1)
PLIST="$APP/Info.plist"
[ -f "$PLIST" ] || { echo "没有 Info.plist: $APP"; exit 1; }

echo "改包对象: $APP"

pb() {  # pb <key> <type> <value>
  /usr/libexec/PlistBuddy -c "Set :$1 $3" "$PLIST" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Add :$1 $2 $3" "$PLIST"
}

[ -n "${BUNDLE_ID:-}" ]    && { pb CFBundleIdentifier string "$BUNDLE_ID"; echo "bundle_id -> $BUNDLE_ID"; }
[ -n "${DISPLAY_NAME:-}" ] && {
  pb CFBundleDisplayName string "$DISPLAY_NAME"
  pb CFBundleName string "$DISPLAY_NAME"
  echo "name -> $DISPLAY_NAME"
}
[ -n "${VERSION:-}" ]      && { pb CFBundleShortVersionString string "$VERSION"; echo "version -> $VERSION"; }
[ -n "${BUILD_NUMBER:-}" ] && { pb CFBundleVersion string "$BUILD_NUMBER"; echo "build -> $BUILD_NUMBER"; }

# 常用便利开关（已存在则跳过）
/usr/libexec/PlistBuddy -c "Print :UIFileSharingEnabled" "$PLIST" >/dev/null 2>&1 \
  || /usr/libexec/PlistBuddy -c "Add :UIFileSharingEnabled bool true" "$PLIST"
/usr/libexec/PlistBuddy -c "Print :ITSAppUsesNonExemptEncryption" "$PLIST" >/dev/null 2>&1 \
  || /usr/libexec/PlistBuddy -c "Add :ITSAppUsesNonExemptEncryption bool false" "$PLIST"

# ---- dylib 注入 ----
if [ -n "${DYLIB_ASSET:-}" ] && [ -n "${DYLIB_TAG:-}" ]; then
  mkdir -p work/dylib
  gh release download "$DYLIB_TAG" --pattern "$DYLIB_ASSET" --dir work/dylib --clobber
  SRC=$(ls work/dylib/*.dylib | head -1)
  EXEC_NAME=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$PLIST")
  EXEC="$APP/$EXEC_NAME"
  mkdir -p "$APP/Frameworks"
  cp "$SRC" "$APP/Frameworks/$(basename "$SRC")"
  echo "注入 $(basename "$SRC") -> $EXEC"

  if [ ! -x work/insert_dylib ]; then
    rm -rf work/insert_dylib-src
    git clone --depth 1 https://github.com/Tyilo/insert_dylib work/insert_dylib-src
    clang -O2 -o work/insert_dylib work/insert_dylib-src/insert_dylib/main.c
  fi
  work/insert_dylib --strip-codesig --inplace --all-yes \
    "@executable_path/Frameworks/$(basename "$SRC")" "$EXEC"
  echo "--- 注入后 dylib 依赖 ---"
  otool -L "$EXEC" | grep -i Frameworks || true
fi

echo "--- 当前 Info ---"
/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$PLIST"
/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$PLIST" 2>/dev/null || true
