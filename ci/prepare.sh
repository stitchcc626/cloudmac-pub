#!/bin/bash
# 准备 work/x/Payload/*.app：patch 模式解包输入 IPA，build 模式用 xcodebuild 产包
set -euo pipefail
mkdir -p work

case "$MODE" in
  patch)
    [ -n "$PAYLOAD_TAG" ] || { echo "payload_tag 为空"; exit 1; }
    mkdir -p work/in
    gh release download "$PAYLOAD_TAG" --pattern '*.ipa' --dir work/in --clobber
    IPA=$(ls work/in/*.ipa | head -1)
    echo "输入: $IPA ($(du -h "$IPA" | cut -f1))"
    rm -rf work/x && mkdir -p work/x
    unzip -q "$IPA" -d work/x
    ;;

  build)
    [ -n "$REPO_URL" ] || { echo "repo_url 为空"; exit 1; }
    rm -rf work/src
    # 私有仓库需要带 token 克隆（token 会被 GitHub 自动打码）
    CLONE_URL="$REPO_URL"
    case "$CLONE_URL" in
      https://github.com/*) CLONE_URL="https://x-access-token:${GH_PAT:-$GH_TOKEN}@github.com/${CLONE_URL#https://github.com/}" ;;
    esac
    if [ -n "$REPO_REF" ]; then
      git clone --depth 1 -b "$REPO_REF" "$CLONE_URL" work/src
    else
      git clone --depth 1 "$CLONE_URL" work/src
    fi
    cd work/src
    [ -f Podfile ] && { pod install --repo-update || pod install; }

    # 有些工程用 XcodeGen 描述（只有 project.yml），运行时生成 .xcodeproj
    if [ -z "$PROJECT" ] && [ -f project.yml ] && ! ls -d ./*.xcodeproj >/dev/null 2>&1; then
      echo "检测到 project.yml → xcodegen 生成工程"
      command -v xcodegen >/dev/null 2>&1 || brew install -q xcodegen
      xcodegen generate
    fi

    if [ -n "$PROJECT" ]; then
      case "$PROJECT" in
        *.xcworkspace) ARGS=(-workspace "$PROJECT") ;;
        *)             ARGS=(-project   "$PROJECT") ;;
      esac
    else
      WS=$(ls -d *.xcworkspace 2>/dev/null | grep -v '^Pods' | head -1 || true)
      PJ=$(ls -d *.xcodeproj   2>/dev/null | grep -v '^Pods' | head -1 || true)
      if [ -n "$WS" ]; then ARGS=(-workspace "$WS"); else ARGS=(-project "$PJ"); fi
    fi

    if [ -z "$SCHEME" ]; then
      xcodebuild "${ARGS[@]}" -list -json > /tmp/list.json
      SCHEME=$(python3 -c "import json;d=json.load(open('/tmp/list.json'));w=d.get('workspace') or d.get('project');print(w['schemes'][0])")
    fi
    echo "project=${ARGS[*]}  scheme=$SCHEME"

    xcodebuild "${ARGS[@]}" -scheme "$SCHEME" -configuration Release -sdk iphoneos \
      -destination 'generic/platform=iOS' -derivedDataPath "$PWD/../dd" \
      CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" \
      build | tail -300

    cd "$GITHUB_WORKSPACE"
    rm -rf work/x && mkdir -p work/x/Payload
    APPS=$(ls -d work/dd/Build/Products/Release-iphoneos/*.app 2>/dev/null | head -1)
    [ -n "$APPS" ] || { echo "编译产物缺失"; ls -R work/dd/Build/Products | head -50; exit 1; }
    cp -R "$APPS" work/x/Payload/
    ;;

  selfcheck)
    # 自检：造一个含真实 Mach-O 的假 app，验证 改包→签名→打包 全链路
    rm -rf work/x && mkdir -p work/x/Payload/SelfCheck.app/Frameworks
    APP=work/x/Payload/SelfCheck.app
    printf '#include <stdio.h>\nint main(){printf("cloudmac selfcheck\\n");return 0;}\n' > /tmp/main.c
    clang -arch arm64 -o "$APP/SelfCheck" /tmp/main.c
    printf 'int fake(void){return 42;}\n' > /tmp/lib.c
    clang -arch arm64 -dynamiclib -o "$APP/Frameworks/libfake.dylib" /tmp/lib.c
    echo '{"CFBundleExecutable":"SelfCheck","CFBundleIdentifier":"com.cloudmac.selfcheck","CFBundleName":"SelfCheck","CFBundleDisplayName":"SelfCheck","CFBundleShortVersionString":"1.0","CFBundleVersion":"1","CFBundlePackageType":"APPL","MinimumOSVersion":"14.0"}' \
      | plutil -convert xml1 -o "$APP/Info.plist" -
    echo "selfcheck app 已生成: $(file "$APP/SelfCheck")"
    ;;

  *) echo "未知 mode: $MODE"; exit 1 ;;
esac

ls -d work/x/Payload/*.app
