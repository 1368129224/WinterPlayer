# AGENTS.md

本文件面向在本仓库工作的 AI Agent 与协作者。修改前先读完本文件；与代码冲突时以实际代码为准，并顺手更新本文件。

## 1. 仓库定位

Flutter 安卓影视/短剧应用（Dart 包名 `duanju_app`，构建标识 `winterplayer`，显示名「WinterPlayer」）。
UI 用 Flutter，站源解析、播放、下载、缓存等核心逻辑在 `native/` 的 Go 代码里，通过 `c-shared` + FFI 暴露给 Dart。
仓库是上游 `Xanerix/guoapp` 的安卓-only 分叉：已移除其他平台分发、上游遥测与文档，改用自建更新与设备遥测服务；站源模块与模块索引由 GitHub Actions 定时从上游同步到 `vendor/`。

### 硬性约束（不要违反）

1. **只做安卓**。仓库只有 `android/` 平台目录与安卓 CI；不要新增 `ios/`、`macos/`、`windows/`、`linux/` 目录或对应构建脚本/工作流。`lib/` 中仍残留部分桌面/iOS 相关 Dart 代码（`window_manager`、`desktop_player_bindings.dart`、`ios_mpv_queue_player.dart` 等），保持原样即可，不要据此恢复平台目录。
2. **仅保留自建启动设备遥测与公告**。不恢复上游的 `shareUsage` / `reportUsage` 统计开关或第三方埋点。当前联网「自家」请求全部指向 `UPDATE_SERVER_URL`：启动门禁检查更新（`GET /v1/latest`）、检查完成后后台静默上报一次冷启动设备信息（`POST /v1/telemetry`），以及拉取生效公告并弹窗（`GET /v1/announcement`）。采集范围限定在零弹窗权限的 A/B/C/D 组（设备标识 `androidId`/`widevineId`/`installId`、硬件与屏幕参数、系统与 App 环境、网络类型/运营商/电量），不申请电话/定位等敏感权限。服务端按设备唯一标识 UPSERT 更新 SQLite，不重复插入行。
3. **不新增文档文件**。本仓库不保留 `README.md`、`CHANGELOG.md`、`DEVELOPMENT.md` 等说明文档，发布流程也不读取 `CHANGELOG.md`。唯一保留的文本是 `LICENSE` 与本文件。
4. 不要为了让某处通过而绕过签名校验、关闭 `--fatal-infos` 之外的检查，或把测试改成永远通过。

### 分叉定制（有意为之，勿恢复）

- 使用条款删掉了原第 1、4、8 条（开源声明、模块自行安装、数据只存本机三条）。
- 关于页：应用名 + 版本改用 `SettingsTile(title: appName, subtitle: 版本)`（放 trailing 会把 `WinterPlayer` 挤成竖排）；不显示「播放调试日记」、「GitHub · 原作者」、「感谢赞助」。
- 数据页不提供 WebDAV 云同步：`_data` 不再放 `WebDavCard`，`app.dart` 不创建 `WebDavSyncController`（`webdav_card.dart` / `lan_webdav_dialog.dart` / `diary_view.dart` 暂时是未引用的孤立文件）。
- 外观默认值：`themeMode` 默认 `dark`，`pureBlack` 默认 `true`。
- 模块：`native/core/module_index.go` 的 `moduleIndexAddresses` / `moduleFileAddresses` 均为空（不访问任何在线模块仓库），内置模块仍走 `vendor/` → `native/core/bundled`；「我的」页不显示模块入口（`mine_page.dart` 已移除两处）。
- 主界面不显示「切换站源」按钮：`lib/ui/widgets/source_bar.dart` 不再渲染 switcher（`onSwitchSource` 参数保留但未使用）。
- 启动强制检查更新 + 后台设备遥测 + 公告弹窗：`UpdateGate`（`lib/ui/update_prompt.dart`，挂在 `app.dart` 的 `home` 最外层）先请求更新服务器，失败就停在「无法连接更新服务器」页（只有退出/重试），连上后放行并在后台静默执行一次 `POST /v1/telemetry`（每次冷启动上报一次；原生采集见 `android/app/src/main/kotlin/com/guoapp/DeviceTelemetry.kt`，发送逻辑见 `native/core/app_update.go` 的 `reportTelemetry`），随后请求 `GET /v1/announcement` 弹出当前生效公告（支持 `showOnce` 按 `id` 记本机已读、`linkUrl` 跳转与 `blocking` 强制阻断）。设置里已删掉「启动时检查更新」开关（`store.checkUpdates` 字段仅为备份兼容保留），`_checkAppUpdateAtStartup` 已移除；更新弹窗也不再提供「不再提醒」，只保留「忽略此版本」。
- 追剧/历史页毛玻璃标题栏：`headerExtent` 要额外加上 `FrostedPageHeader.defaultFeather`（22），否则搜索框顶部会被标题栏背景盖住。

## 2. 目录地图

| 路径 | 作用 |
| --- | --- |
| `lib/` | Dart 层：`main.dart` 入口、`core_bridge.dart`（FFI 请求封装）、`local_store.dart`（本地存储/备份）、`ui/`（各页面与组件）、`app_language*.dart` 与 `native_messages*.dart`（中英文案） |
| `native/core/` | Go 核心：`app_runtime.go` 是 action 分发总入口，其余按功能分文件（目录/详情/播放/下载/缓存/更新/模块等），`*_test.go` 为对应测试 |
| `native/bridge/` | `c-shared` 出口，导出 `DuanjuRequest` / `DuanjuFree` |
| `native/cmd/moduletool/` | 站源模块打包工具 |
| `native/core/bundled/` | 构建期由 `BUNDLED_MODULES` 复制进来的内置模块，**不入库**（只有 `.gitkeep`），Go 用 `//go:embed all:bundled` 打进 `.so` |
| `vendor/hongguo/` | 从上游 APK 提取的内置站源模块（`manifest.json` + `main.js`），由 `sync-upstream.yml` 定时更新，**入库**，构建时作为 `BUNDLED_MODULES` |
| `vendor/modules/index.json` | 上游模块索引的同步副本，客户端 `module_index.go` 优先读本仓库镜像（失败退回上游地址） |
| `update-server/` | 自建检查更新、遥测与公告服务（`server.py` + `admin.html`，Python 标准库，无依赖）：`GET /v1/latest` 返回最新版本，`GET /v1/announcement` 返回当前生效公告，`/dl/<file>` 发 APK，`POST /v1/telemetry` 按设备唯一标识 UPSERT 写入 `telemetry.db`，`GET /admin` 提供受 `ADMIN_PASSWORD` 保护的 Web 管理后台（浏览遥测、发送/开关/删除公告） |
| `android/` | 安卓工程；`app/src/main/kotlin/com/guoapp/` 是播放器/媒体控制/输入桥等 Kotlin 代码（包名路径与 `namespace` 保持原样，`applicationId` 与它无关） |
| `scripts/` | 构建与打包脚本（见下），含 `extract_bundled_module.py`（从上游 APK 提取内置模块） |
| `benchmark/` | 播放性能基准工具（含 adb/NDK 辅助脚本），不参与发布 |
| `test/` | Flutter 测试；`test/support/` 提供站源 fixture |

## 3. 构建与测试

工具链版本以 CI 为准：Flutter 3.50.4（Dart 3.14.4，`pubspec.lock` 由该版本生成，CI 用 `flutter pub get --enforce-lockfile` 校验，改依赖后要同步提交 lock）、Go 版本见 `native/go.mod`（1.26.10）、Java 17、Android compileSdk 36 / minSdk 24、NDK 28.2.13676358、Python 3.12。

```bash
# 依赖
flutter pub get

# 原生核心 + APK（需要 ANDROID_HOME，NDK 默认 $ANDROID_HOME/ndk/28.2.13676358 或 ANDROID_NDK_HOME）
BUNDLED_MODULES=vendor/hongguo python scripts/build_android.py                 # 全部 ABI
BUNDLED_MODULES=vendor/hongguo python scripts/build_android.py --abi arm64-v8a # 单个 ABI
# 产物：dist/android/winterplayer-<version>-<abi>.apk

# 只构建 Go 核心
python scripts/build_native.py --platform android

# 测试
flutter test --dart-define=DISABLE_REMOTE_IMAGES=true   # 禁网测试（DISABLE_REMOTE_IMAGES 关掉远程封面）
flutter test --dart-define=ONLY_HONGGUO=true            # 测试只启用内置站源（关掉其它站源 fixture）
go test ./...                                            # 在 native/ 下

# 从上游 APK 提取内置模块（sync-upstream.yml 的本地等价操作）
python scripts/extract_bundled_module.py --apk app.apk --module hongguo --out vendor/hongguo
```

`scripts/build_android.py` 依次执行：`build_native.py`（Go → `android/app/src/main/jniLibs/<abi>/libduanju_core.so`）→ `flutter build apk --release --split-per-abi` → `package_release.py`（校验 APK 内原生库齐全后复制到 `dist/android/`）。

`scripts/generate_brand_assets.py` 从 `scripts/brand_icon.svg` 生成安卓图标（各密度 `ic_launcher` / `ic_launcher_foreground` / `ic_launcher_monochrome`）与电视横幅，需要 `pip install pillow resvg-py`；脚本里的 `background()` 负责深蓝渐变底色，`brand_icon.svg` 只画白色前景（雪花 + 播放键），monochrome 版本依赖脚本替换 ` filter="url(#shadow)"`，改 SVG 时保留这个属性写法。

## 4. 构建期配置

全部通过环境变量注入，未设置即为空（功能自动关闭），不要写死到源码里。

| 变量 | 作用 |
| --- | --- |
| `PACKAGE_NAME` | `applicationId`，默认 `com.winterplayer.app`（`namespace` 固定 `com.guoapp`，与它无关）；改包名只需设 CI 变量 |
| `PACKAGE_VERSION_SUFFIX` | 追加到版本号后的后缀（pre-release 用） |
| `BUILD_CHANNEL` | 显示在版本号后的渠道文案（`--dart-define`） |
| `UPDATE_SERVER_URL` | 逗号分隔的更新服务地址，注入 Go 的 `nativeUpdateServer`；为空时检查更新直接跳过 |
| `PROJECT_URL` | 可选。填了则要求更新服务器返回的 `url` 属于 `{PROJECT_URL}/releases/`，并自动拼 GitHub Release 下载链接 + 镜像加速；留空则直接使用更新服务器返回的 `url` / `downloadUrl`（自建服务器模式），同时也用于设置页 GitHub 链接（`--dart-define`） |
| `MODULE_UPDATE_URL` / `MODULE_UPDATE_PUBLIC_KEY` | 云更新模块商店地址与 ed25519 验签公钥（可选，本仓库默认不启用） |
| `TELEGRAM_GROUP_URL` / `TELEGRAM_CHANNEL_URL` | 设置页「相关链接」（`--dart-define`） |
| `BUNDLED_MODULES` | 逗号分隔的内置站源模块目录，默认 `vendor/hongguo`（目录内需有 `manifest.json` 与 `main.js`） |

### 检查更新与遥测协议（`native/core/app_update.go`）

1. **检查更新**：客户端 `GET {UPDATE_SERVER_URL}/v1/latest`，期望 200 + JSON：

```json
{"version":"2.0.8+120","url":"https://example.com/releases/tag/app-v2.0.8-120","downloadUrl":"https://example.com/winterplayer-2.0.8+120-arm64-v8a.apk"}
```

- `version` 必须是 `X.Y.Z+N` 形式，且大于当前版本才会提示更新。
- `downloadUrl` 可省略；`url` 和 `downloadUrl` 至少要有一个。
- 配了 `PROJECT_URL` 时走 GitHub Releases 校验 + 镜像加速（`url` 必须属于本项目）；没配 `PROJECT_URL` 时直接使用服务器给的地址。

2. **冷启动遥测**：检查更新成功后，客户端在后台异步 `POST {UPDATE_SERVER_URL}/v1/telemetry`（每次冷启动一次，失败静默忽略）。请求体 JSON 含设备标识（`androidId` / `widevineId` / `installId`）、硬件参数（厂商/品牌/型号/SoC/ABI/CPU 核数/RAM/存储/屏幕分辨率与刷新率/是否 TV 与模拟器）、系统与 App 环境（Android 版本/API/安全补丁/指纹/版本/包名/安装来源/语言/时区）、网络与状态（网络类型/运营商/电量与充电状态）。服务端（`update-server/server.py`）以 `android:<androidId>`（回退 `widevine:` → `install:`）为主键执行 SQLite UPSERT，同一设备只更新不重复插行并累加 `launch_count`。

3. **弹出公告**：`GET {UPDATE_SERVER_URL}/v1/announcement`，无生效公告时返回 `{"active": false}`，有生效公告时返回 `{"active": true, "id": "...", "title": "...", "content": "...", "linkUrl": "...", "linkLabel": "...", "showOnce": true, "blocking": false}`。客户端在 `UpdateGate` 放行后拉取并弹窗（网络错误或 404 静默跳过）；`showOnce=true` 时点「我知道了」记录 `store.dismissedAnnouncement` 避免重复弹出，`blocking=true` 时强制阻断仅保留退出与可选链接。

4. **Web 管理后台**：配置环境变量 `ADMIN_PASSWORD` 后启用 `/admin`（`update-server/admin.html`）与 `/api/admin/*`（HMAC-SHA256 HttpOnly Cookie 会话 + Bearer 鉴权 + 登录失败限流），支持在线浏览/搜索/删除遥测设备、发布/编辑/启停/删除公告，以及实时预览 `/v1/latest` 与 `/v1/announcement` 响应。

### CI 工作流

`build.yml`（手动触发，`release_type` 选 `release` / `pre-release`）

- 版本号取自 `pubspec.yaml` 的 `version: X.Y.Z+N`；正式版 tag 为 `app-vX.Y.Z-N`（重复 tag 会失败，需先提升版本号）；pre-release 复用固定 tag `app-pre-release`，后缀 `-pre.YYYYMMDD.<sha7>`。
- 签名已配置：secrets `SIGNING_KEYSTORE_BASE64` / `SIGNING_KEYSTORE_PASSWORD` / `SIGNING_KEY_ALIAS` / `SIGNING_KEY_PASSWORD`，变量 `SIGNING_CERT_SHA256`；构建后校验 v1/v2/v3 签名与证书指纹。未配置时退回 debug 签名并在发布说明标注。
- 内置模块直接取仓库里的 `vendor/hongguo`，不再需要上游私有仓库权限。
- 仓库变量：`UPDATE_SERVER_URL`、`PROJECT_URL`、`MODULE_UPDATE_URL`、`MODULE_UPDATE_PUBLIC_KEY`、`PACKAGE_NAME`、`TELEGRAM_GROUP_URL`、`TELEGRAM_CHANNEL_URL`、`SIGNING_CERT_SHA256`、`TELEGRAM_CHAT_ID`、`APK_SITE_URL`（可选，默认 `https://apk.zooter.qzz.io`）。
- `checks` job 的 format / analyze / test / vet 均为 `continue-on-error`，只展示不阻塞出包。

`publish-apk-site.yml`（手动触发）

- 从当前分支编译 `arm64-v8a` 签名版 APK（校验 v1/v2/v3 签名与证书指纹，内置 `vendor/hongguo`），直接调用 `POST {APK_SITE_URL}/api/v1/publish` 发布到 `apk.zooter.qzz.io`（`slug=winterplayer`、`category=影音`、`replaceIcon=true`、`directEnabled=true`），不创建 GitHub Release；认证使用 Secret `APK_SITE_TOKEN`。触发时可选填 `description`、`subtitle`、`clear_other_arches`。

`sync-upstream.yml`（每天 18:00 UTC + 手动触发）

- 下载上游 `Xanerix/guoapp` 最新 release 的 `*-arm64-v8a.apk`，用 `scripts/extract_bundled_module.py` 从 `libduanju_core.so` 里提取内嵌的明文模块到 `vendor/<module_id>/`（默认 `hongguo`），并校验 `node --check`。
- 同步 `https://raw.githubusercontent.com/guoapp-modules/index/main/index.json` 到 `vendor/modules/index.json`。
- 有变化时以 `github-actions[bot]` 提交并推送（`chore: 同步上游站源模块 ...`）；无变化则不动。
- 上游内置模块仓库（`guoapp-modules/hongguo`）是私有的，只能从发布产物提取；上游改了嵌入方式导致提取失败时该工作流会失败，需要更新 `extract_bundled_module.py`。

## 5. 代码约定

- **Dart**：`flutter_lints`；改完跑 `dart format lib test`。UI 文案一律中文原文 + 英文映射：中文写在调用处（`tr('中文')`），英文加到 `lib/app_language_en.dart`；Go 返回的错误文案在 `lib/native_messages_en.dart` 里映射（含正则形式），新增错误消息要同步补映射。`app_build.dart` 的 `appName`/`appSlug` 是应用名与产物 slug 的唯一来源。
- **Go**：`native/core` 新增 action 时，要在 `app_runtime.go` 的 `nativeDispatch` 里加 case，在 `lib/core_bridge.dart` 的抽象类与实现里各加一个方法，并在 `native_messages_en.dart` 补错误映射。返回结构用 `map[string]any`/结构体，错误用中文 `errors.New`/`fmt.Errorf`（Dart 侧再翻译）。
- **本地数据**：`local_store.dart` 负责用户配置与备份；`_backupFlagDefaults` / `_movedFlags` 决定哪些键进备份，新增设置项要一并登记。
- **敏感行为**：无痕模式（incognito）下不要写缓存、不要发目录请求；核心侧已有 `engine.downloader.isIncognito(source)` 之类的判断，新功能沿用。
- **测试**：`test/flutter_test_config.dart` 会调用 `installSourceFixture()` 提供离线站源 fixture，并用 `PackageInfo.setMockInitialValues` 固定当前版本号（`UpdateGate` 启动门禁要读它，否则会卡在检查更新页）；测试不应访问真实网络（用 `DISABLE_REMOTE_IMAGES=true`）。改动 Go 里的构建标识（`nativeAppBuildSlug`）或包名常量后，记得同步 `native/core/app_update_test.go` 等测试里的期望值。

## 6. 常见改动位置

| 想改什么 | 改哪里 |
| --- | --- |
| 应用显示名 | `lib/app_build.dart`（`appName`，当前 `WinterPlayer`）、`lib/app_language_en.dart`（英文映射）、`android/app/build.gradle.kts`（`appLabel`）、`scripts/app_build.py`（`display_name`）、`.github/workflows/build.yml` 的 Release 标题 |
| 产物 slug / APK 文件名 | `scripts/app_build.py` 的 `slug`、`lib/app_build.dart` 的 `appSlug`、`native/core/app_update.go` 的 `nativeAppBuildSlug`（当前都是 `winterplayer`，改要三处一致并同步测试） |
| 模块商店请求头 | `native/core/module_cloud_update.go` 的 `managedModuleClient`（当前 `winterplayer`，服务端需与之对应） |
| 包名 | CI 变量 `PACKAGE_NAME`（或本地环境变量），默认值在 `scripts/app_build.py` 与 `build.gradle.kts`（当前 `com.winterplayer.app`） |
| 版本号 | `pubspec.yaml` 的 `version` |
| 检查更新地址/协议 | 变量 `UPDATE_SERVER_URL`（**必须配置**，否则启动会被 `UpdateGate` 拦住）；客户端在 `native/core/app_update.go`，自建服务端见 `update-server/server.py`，协议见上文「检查更新协议」 |
| 同步上游站源模块 | `.github/workflows/sync-upstream.yml` + `scripts/extract_bundled_module.py`；提取结果在 `vendor/hongguo/` |
| 模块索引地址 | `native/core/module_index.go` 的 `moduleIndexAddresses`（前 5 条指本仓库 `vendor/modules/index.json` 镜像，后 3 条是上游兜底；列表长度必须与 `moduleFileAddresses` 相等，有测试断言） |
| 新增/调整 UI 文案 | 调用处 + `lib/app_language_en.dart` |
| 站源适配 | `native/core/` 内对应 provider 文件，以及站源模块（内置模块来自 `vendor/<id>/`，其他模块通过模块商店提供） |
