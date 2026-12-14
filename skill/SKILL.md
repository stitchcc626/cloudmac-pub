---
name: github-cloud-mac-ipa
description: 用 GitHub Actions 的免费 macOS runner（云 Mac）编译源码成 IPA、修改现成 IPA（换包名/名字/版本/注入 dylib/重签名/重新打包）。当用户没有 Mac 却要打包 iOS App、破解或改包、给 IPA 换签名、批量处理 IPA 时使用。
---

# GitHub 云 Mac：编译 / 修改 IPA

用 GitHub Actions 的 macOS runner 当一台免费 Mac。改包和编译都在云端跑，
本机（iSH）只负责上传、触发、取回产物。

## 目录

```
/var/minis/skills/github-cloud-mac-ipa/
├── SKILL.md
└── scripts/
    ├── cloudmac.py        # 命令行客户端（全流程）
    └── ci/                # 推到 GitHub 的模板
        ├── cloudmac.yml   # 工作流（.github/workflows/）
        ├── prepare.sh     # 取输入 / xcodebuild
        ├── patch.sh       # 改 Info.plist、注入 dylib
        ├── sign.sh        # adhoc / 证书签名
        ├── package.sh     # 打包成 .ipa
        └── publish.py     # 把 IPA 推到 OUT_REPO 的 dist/ 拿直链
```

技能本体可备份到 GitHub（`skill/` 目录），本地被清空也能一键还原：
`./cloudmac.py backup` / `./cloudmac.py restore`。

## 🚨 只走公开仓库（硬约束）

本账号的私有仓库 macOS 额度**已用完**，私有仓库的 job 会 0 步直接失败。
所有操作一律用公开仓库：默认 `stitchcc626/cloudmac-pub`。

公开仓库的代价，必须知道：

- **上传的原始 IPA 会短暂公开**：`patch` 会把样本作为 release 资产传到公开仓库，
  云端用 `gh release download` 取。跑完自动删除该 release（默认行为，`--keep-payload` 可保留）。
- **产物也公开**：artifact 和 `--publish` 直链对任何登录用户可下载。
  给私人 App 改包时，记得改完取回本地后清理仓库里的产物（`./cloudmac.py rm --tag <tag>`）。
- 不想留痕就别用 `--publish`，走 `--watch` 下载到本机即可。

## 前置（本机已配好，换账号时才需要重来）

1. 令牌：`GITHUB_TOKEN` 环境变量，或 `/root/.config/cloudmac/token`（0600）。
   需要 `repo` + `workflow` 权限。
2. 运行仓库：`stitchcc626/cloudmac-pub`（公开，macOS 分钟不限量）。
3. 仓库 secret `CLOUDMAC_PAT`：跨仓库发布、或编译私有源码仓库时才需要
   （`github.token` 只能读/写本仓库）。公开仓库编译公开源码不需要。

换账号：`./cloudmac.py init --repo cloudmac-pub`（默认就是公开），
需要私有仓库才加 `--private`。

## ⚠️ 计费拦截（2026-12 实际踩到）

私有仓库报 `The job was not started because recent account payments have failed
or your spending limit needs to be increased`，job 0 步直接失败、没有日志：

- 这是 **GitHub 账户计费**问题，不是技能坏了。私有仓库的 macOS 分钟走付费额度。
- 本账号已耗尽 → 固定用公开仓库，别再建私有仓库跑。
- `watch` 会自动读出这条原因并提示，不会只丢一句「构建失败」。

还会遇到另一种「不是技能的问题」：`The job was not acquired by Runner of type hosted`
（macOS 机器被抢光）。过几分钟重跑同一条命令即可，`watch` 也会给出提示。



## 三种模式

| 模式 | 用途 | 耗时 |
|---|---|---|
| `patch` | 拿现成 IPA，改包名/名字/版本、注入 dylib、重签名、重新打包 | 40–70 秒 |
| `build` | 给 git 仓库地址，xcodebuild 编出 IPA（CocoaPods / XcodeGen / SPM 自动处理） | 1–3 分钟 |
| `selfcheck` | 自检：造一个含真实 Mach-O 的假 app 走完整链路。怀疑环境坏了先跑它 | ~40 秒 |

## 常用命令

所有命令都在 `/var/minis/skills/github-cloud-mac-ipa/scripts` 下执行。

```bash
# 改包：换包名 + 换名字 + 改版本 + 自签
./cloudmac.py patch app.ipa --bundle-id com.me.app --display-name "新名字" \
               --version 2.0.0 --build-number 200 --sign adhoc

# 只重签名（不改任何东西）
./cloudmac.py patch app.ipa --sign adhoc

# 注入 dylib（插件 / TrollFools 那种）
./cloudmac.py patch app.ipa --dylib hook.dylib --sign adhoc

# 从源码编译
./cloudmac.py build https://github.com/user/proj.git --scheme MyApp --sign adhoc
./cloudmac.py build https://github.com/user/proj.git --ref dev \
               --project App.xcworkspace --scheme MyApp

# 抢不到 macOS 机器时换个池子（容量紧张常见）
./cloudmac.py patch 应用.ipa --runner macos-14 --sign adhoc

# 发布：把 IPA 推到 owner/repo 的 dist/，拿永久直链（同仓库不需 secret）
./cloudmac.py build <repo_url> --publish stitchcc626/cloudmac-pub

# 备份 / 还原技能本体（本地被清空时救命）
./cloudmac.py backup
./cloudmac.py restore

# 自检
./cloudmac.py run --mode selfcheck --sign adhoc

# 看状态 / 日志 / 重新取产物
./cloudmac.py status
./cloudmac.py logs <run_id> --lines 300
./cloudmac.py get <run_id> --out /tmp/out

# 清理中转 release
./cloudmac.py rm in-20261213-142530
```

`--watch`（默认）会等到构建结束，自动下载产物到 `/var/minis/workspace/cloudmac-out-<run_id>/`，
并复制一份到 `/var/minis/attachments/`（可直接在对话里点开）。`--no-watch` 只触发。

## 签名方式 `--sign`

- `adhoc`：无证书自签。**只能**装到：TrollStore（iOS ≤ 17.0）、越狱机、或用
  Sideloadly / AltStore / 爱思助手 + 自己证书再签一次。改包后最常见的产物。
- `none`：完全不签，包能打出来但基本装不上，用于只检查内容。
- `cert`：用开发者证书签，能直接装普通设备。先上传证书包：
  ```bash
  ./cloudmac.py certs dev.p12 dev.mobileprovision --password 'p12密码' --tag certs
  ./cloudmac.py patch app.ipa --sign cert --cert-tag certs
  ```
  ⚠️ 证书包就是 release 资产，**公开仓库会泄漏证书**——只对私有仓库使用。
  证书必须和 bundle id 匹配（或通配 `com.me.*`），否则装不上。

`--cert-tag` 指向的 release 里要有：`cert.p12`、`profile.mobileprovision`、`pass.txt`。

## 平台限制（重要）

- runner 镜像：`macos-15`（Xcode 16.x，arm64）。要改版本改 `ci/cloudmac.yml` 第一行 `runs-on`。
- 免费额度：**公开仓库 macOS 分钟数不限量**；私有仓库免费计划 2000 分钟/月，
  macOS 按 10 倍计费 → 实际约 **200 分钟/月**。改包一次 ~1 分钟，编译 1–3 分钟。
  算下来私有仓库一个月能跑 60–100 次，够日常用。额度见 Settings → Billing。
- 单次 job 上限 6 小时（本模板设了 45 分钟超时）。
- 产物 artifact 保留 90 天，单个 artifact 上限 2 GB 压缩后。
- release 资产单个上限 2 GB；**IPA 超过 ~1.5 GB 别走这条路**。
- 换包名**不会**改二进制里的硬编码，某些 App 会把 bundle id 写在代码里，改完可能闪退。

## 工作流输入（手改或 `run --input` 时看这张表）

工作流只有 10 个 input 名额，所以几个参数被合并打包：

| input | 含义 | 合并格式 |
|---|---|---|
| `mode` | patch / build / selfcheck | — |
| `payload_tag` | 输入 IPA 所在 release tag | — |
| `repo_src` | 源码地址 | `url@ref` |
| `target` | 工程与 scheme | `App.xcworkspace::MyApp` |
| `bundle_id` | 新包名 | — |
| `display_name` | 新显示名 | — |
| `version` | 版本 | `1.2.3+45`（+ 后面是 build number） |
| `sign` | adhoc / none / cert | — |
| `cert_tag` | 证书包 release tag | — |
| `dylib` | 要注入的 dylib | `tag::hook.dylib` |

## 中转文件会自动清理

`patch` 把样本传到公开仓库的 `in-<时间戳>` release，跑完**自动删除**。
进程中途断网导致没删掉时，手动清：`./cloudmac.py rm --tag in-20261214-224330`。
`--keep-payload` 可保留（重跑同一份样本时省一次上传）。

## 排错顺序

1. `./cloudmac.py logs` 看最后 60 行，失败时 `watch` 也会自动打印日志末尾。
2. 改过模板后必须 `./cloudmac.py push` 才会生效（模板只存在仓库里，不自动同步）。
3. `actionlint ci/cloudmac.yml` 做静态检查（已装，`-shellcheck=` 可跳过风格告警）。
4. 工作流**必须**在 `.github/workflows/` 下，放根目录 GitHub 完全不认（踩过）。
5. 报 `Repository not found`：源仓库是私有的，检查 secret `CLOUDMAC_PAT` 是否存在/过期。
6. 报 `inputs ... 10` 之类：`workflow_dispatch` 最多 10 个 input，加字段必须合并。
7. 签名相关失败大都是证书/描述文件与 bundle id 不匹配，或 p12 密码错。
8. 想确认整条链路是否健康（跟业务无关）：跑 `--mode selfcheck`。

## 典型配方

**把破解/自签 App 装到 TrollStore**
`patch app.ipa --sign adhoc` → 取回 IPA → AirDrop 到设备 → TrollStore 打开安装。

**自己改个 App 的名字和图标位置做备份版**
`patch app.ipa --bundle-id com.me.app2 --display-name "工作版"` —— 包名必须改，
否则和原 App 冲突装不上。

**给开源项目出个可安装包**
`build https://github.com/xxx/yyy.git --sign cert --cert-tag certs`。

**批量改包**：写个 for 循环调 `patch`，每次换 `--bundle-id`；每轮会新开一个 run，
私有仓库注意分钟数。

**怀疑云端环境坏了先冒烟**：`run --mode selfcheck`（不依赖任何输入），
或 `build https://github.com/stitchcc626/cloudmac-demo.git`（编译路由的完整自检仓库）。
