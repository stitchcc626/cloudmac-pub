#!/bin/bash
# 签名：adhoc(自签, 适合 TrollStore/越狱/AltStore 二次签) / none / cert(p12+描述文件)
set -euo pipefail
APP=$(ls -d work/x/Payload/*.app | head -1)
SIGN="${SIGN:-adhoc}"

rm -rf "$APP/_CodeSignature"

case "$SIGN" in
  none)
    echo "跳过签名"
    ;;

  adhoc)
    rm -f "$APP/embedded.mobileprovision"
    # 1) 内嵌二进制（dylib/so）
    find "$APP" -type f \( -name '*.dylib' -o -name '*.so' \) -print0 2>/dev/null |
      while IFS= read -r -d '' f; do codesign -f -s - "$f" 2>/dev/null || echo "跳过 $f"; done
    # 2) Frameworks / PlugIns 下的 bundle，深层优先
    find "$APP" -mindepth 2 -maxdepth 3 \
      \( -name '*.framework' -o -name '*.appex' -o -name '*.app' \) -print0 2>/dev/null |
      while IFS= read -r -d '' f; do codesign -f -s - "$f" 2>/dev/null || true; done
    # 3) 主体
    codesign -f -s - "$APP"
    ;;

  cert)
    [ -f work/cert/cert.p12 ] || { echo "缺 work/cert/cert.p12"; exit 1; }
    KC="$GITHUB_WORKSPACE/work/build.keychain-db"
    KC_PASS="cloudmac-$(openssl rand -hex 8 2>/dev/null || echo buildpass)"
    security create-keychain -p "$KC_PASS" "$KC"
    security set-keychain-settings -lut 7200 "$KC"
    security unlock-keychain -p "$KC_PASS" "$KC"
    security import work/cert/cert.p12 -k "$KC" -P "$(cat work/cert/pass.txt)" \
      -T /usr/bin/codesign -T /usr/bin/security -T /usr/bin/productbuild
    security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$KC_PASS" "$KC" >/dev/null
    security list-keychains -d user -s "$KC" $(security list-keychains -d user | tr -d '"')
    IDENT=$(security find-identity -v -p codesigning "$KC" | sed -n 's/.*"\(.*\)".*/\1/p' | head -1)
    [ -n "$IDENT" ] || { echo "keychain 里没找到签名身份"; security find-identity -v -p codesigning; exit 1; }
    echo "签名身份: $IDENT"

    cp work/cert/profile.mobileprovision "$APP/embedded.mobileprovision"
    security cms -D -i work/cert/profile.mobileprovision > work/profile.plist
    /usr/libexec/PlistBuddy -x -c 'Print :Entitlements' work/profile.plist > work/ent.plist 2>/dev/null || echo '{}' > /dev/null

    find "$APP" -type f \( -name '*.dylib' -o -name '*.so' \) -print0 2>/dev/null |
      while IFS= read -r -d '' f; do codesign -f -s "$IDENT" "$f" 2>/dev/null || true; done
    find "$APP" -mindepth 2 -maxdepth 3 \
      \( -name '*.framework' -o -name '*.appex' \) -print0 2>/dev/null |
      while IFS= read -r -d '' f; do codesign -f -s "$IDENT" "$f" 2>/dev/null || true; done

    codesign -f -s "$IDENT" --timestamp=none --entitlements work/ent.plist "$APP"
    ;;

  *) echo "未知 sign: $SIGN"; exit 1 ;;
esac

echo "--- 签名校验 ---"
codesign -dv --verbose=2 "$APP" 2>&1 | sed -n '1,10p' || true
codesign --verify --deep --strict "$APP" 2>&1 | head -5 || echo "(adhoc 下 verify 报错属正常)"
