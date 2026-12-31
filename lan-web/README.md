# LAN Web 控制台（任务版）

## 视频流与联调

[Windows 开发接入说明](../docs/windows-mjpeg-integration.md) · [无线测试连接步骤](../docs/wireless-test-setup.md)

使用原 X-Token 请求 `GET /api/stream.mjpeg`。Mac 按已配置的目标 UDID 查找配对隧道，按需连接 WDA 9100（可用 IOS_MJPEG_PORT 指定已配置的 WDA 视频端口）。需要 auto 或 wifi 模式。多路观看共享一路上游，慢客户端跳帧。首帧等待 8 秒后仍不可用返回 503，传输中断时服务重连上游，连续 12 秒无新帧后关闭下游，请客户端重新检查设备身份后再拉流。控制台原有 PNG 截图和控制接口保持兼容。

验证命令为 `python3 scripts/measure_wda_mjpeg.py --relay --seconds 30 --concurrent`。本地测试用 `(cd lan-web && python3 -m unittest test_wireless test_mjpeg)`。

## iPhone Wi-Fi 无线自动化

适用场景：iPhone 用 USB 插在 Windows 上给 ECSDKFW 做有线投屏、PCM 语音注入、APP 日志和声音采集；Mac 通过同一局域网的 Wi-Fi 控制这台 iPhone，为 Windows 提供 lan-web API。原有接口路径、请求体和录屏/任务逻辑不变。

### 1. 一次性准备

1. 在 Xcode 中完成这台 iPhone 的配对，并启用通过网络连接；手机和 Mac 在同一个局域网。保持线插在 Mac 上确认一次后，可在 `xcrun devicectl list devices` 中看到该设备。
2. Mac 上需要已有可用的 WDA 构建产物（通常 Mac App 曾建立过一次真机会话即可）。`lan-web` 会优先使用已有的 `WebDriverAgent.xctestrun` 快速启动 WDA；找不到时再用 `xcodebuild build-for-testing` 构建。
3. 复制 `lan-web/ios_config.example.json` 为 `lan-web/ios_config.json`，填写目标 iPhone 的 UDID、WDA 主机和端口。该文件已加入 `.gitignore`。

```json
{
  "connectionMode": "auto",
  "udid": "<目标 iPhone 的 UDID>",
  "wdaHost": "iphone15.coredevice.local",
  "wdaPort": 8100,
  "platformVersion": "27.3",
  "autoStartWDA": true,
  "autoStartAppium": true,
  "appiumUrl": "http://127.0.0.1:4723"
}
```

- `connectionMode`：`auto`（默认，优先复用现有会话，没有时按配置建立 Wi-Fi 会话）、`wifi`（只复用匹配的无线会话）、`usb`（只复用未设置远端 WDA 地址的会话）。
- `wdaHost` 接受 IP、`.local` 主机名、`host:port` 或完整 `http://host:port`。本机拔线后使用 `iphone15.coredevice.local`。从 `xcrun devicectl list devices --json-output -` 查目标 UDID 对应的 `connectionProperties.localHostnames`。填写主机后，建会话只使用该地址。配对隧道在线且主机名匹配时，状态探测使用当前隧道 IP，加快响应。
- Wi-Fi 模式必须填写 `udid`，并核对主机确属该设备。手动填写的 IP 无法仅凭 WDA 状态反查硬件 UDID；配置了 `udid` 后，lan-web 和 Mac App 都会拒绝复用其他 UDID 的会话，避免串设备。
- `appiumUrl` 可指定独立端口（例如 `http://127.0.0.1:4731`）以和 Mac App 自己启动的 Appium 隔离；推荐让 Mac App 与 lan-web 共用由终端启动的 `4723`。
- 环境变量优先于 `ios_config.json`：`IOS_CONNECTION_MODE`、`IOS_UDID`、`IOS_WDA_HOST` / `IOS_WDA_URL`、`IOS_WDA_PORT`、`IOS_PLATFORM_VERSION`、`APPIUM_URL`、`APPIUM_BINARY`、`NODE_BINARY`、`APPIUM_HOME`、`WDA_AUTO_START`、`APPIUM_AUTO_START`、`WDA_LAUNCH_TIMEOUT`、`WDA_XCTESTRUN`、`WDA_PROJECT`、`WDA_DERIVED_DATA`。

### 2. 启动

1. 退出旧的 lan-web 进程，在 Mac 的 IOStest 根目录执行 `bash lan-web/start.sh`。先确认旧进程确实是此项目的 server.py，再停止它。
2. 配置了无线目标后，lan-web 会自动完成：确保本地 Appium 可用 → 检查 WDA `/status` → 必要时用 `xcodebuild` 拉起 WDA → 通过 `appium:webDriverAgentUrl` 和 `appium:wdaRemotePort` 创建 Appium 会话。启动和故障恢复可能需要一分钟以上。期间请求可能等待、超时或返回 503。Windows 侧可轮询状态，手机可用后再采集画面。
3. **Appium 进程的“本地网络”权限**：桌面 App 直接启动的 Appium 子进程可能没有局域网访问权限，表现为 Appium 报 `EHOSTUNREACH`。lan-web 在自己的本地 Appium 出现该错误时会校验并重启它（仅当监听的确实是 Appium 进程）；因此推荐由 `lan-web/start.sh` 先启动 Appium，再打开 Mac App（Mac App 会复用 4723）。关闭自动重启可设 `APPIUM_AUTO_START=false`。
4. 需要 Mac App 保持打开时，可在其「设置 → 自动化连接（iPhone）」选择 Wi-Fi，并填写目标 UDID、WDA 主机和端口；它会和 lan-web 共用同一个 Appium 端口。一个 iPhone 同时只能有一个有效 WDA/Appium 会话。

### 3. `/api/status` 新增字段

原有 `ok`、`session`、`device.width/height`、`recording`、`run` 保持兼容；新增内容如下（失败时也尽量返回设备/WDA 状态）：

- `device.udid`、`device.name`、`device.model`、`device.productType`、`device.osVersion` / `iosVersion`
- `device.connectionType`：当前自动化链路的连接方式 `usb` / `wifi`（Wi-Fi 会话为 `wifi`）；`device.transport` 是 devicectl 看到的物理链路（`wired` / `localNetwork`）；`device.wireless` 表示是否走 Wi-Fi 自动化
- `wda`：`reachable`、`ready`、`url`、`version`、`osVersion`、`error`、`source`（`session` / `configured` / `appium_local`）
- `appium`：`url`、`reachable`、`ready`、`sessionActive`、`sessionStatus`、`sessionId`、`sessionOrigin`（`existing` / `existing_wireless` / `wireless_direct`）
- `automation`：当前生效的 `mode`、`targetUdid`、`wdaHost`、`wdaPort`、`autoStartWDA`、`appiumUrl` 等配置摘要

### 4. 断线恢复行为

- Appium 报会话失效，或 WDA 代理命令出现 `Could not proxy command...` / `ETIMEDOUT` / `ECONNREFUSED` 等连接中断：lan-web 会丢弃旧会话，重新检查/拉起 WDA 并创建新会话。
- 读操作（截图、控件树、窗口尺寸、元素查找、当前 App 等）在恢复后自动重试一次；点击、滑动、输入等有副作用的操作如果是在“连接中断”后失败，**不会自动重发**，避免重复操作；该次请求返回 503，下一次请求或 60 秒保活会自动重建会话。
- 若 `autoStartAppium` 打开且本地 Appium 进程无法访问局域网 WDA，lan-web 只会重启经确认是 Appium 的本地监听进程，然后重试建会话一次。
- 保活线程会周期性检查会话；WDA 被系统挂起或连接短暂中断后，只要手机保持解锁且在同一 Wi-Fi，下一次请求可自动恢复。

### 5. 限制

- `appium:webDriverAgentUrl` 只能连接**已经在 iPhone 上运行**的 WDA；本项目的自动恢复会用 `xcodebuild test-without-building`（必要时 build-for-testing）启动它。WDA 重装/重新签名仍需切回 USB 模式。
- Mac 必须保留与 iPhone 的 Xcode 无线配对；手机休眠、切到没有 IPv6/组播的 Wi-Fi、离网或锁屏过久都可能让 WDA 暂时不可达。Windows 侧的语音测试应把手机自动化视为可失败的辅助能力，继续仪表录像与语音注入。
- 设备型号/名称来自 `xcrun devicectl` 与 Mac App 配置；系统 `devicectl` 偶发失败时字段可能为空，但不会阻断自动化会话。
- 一台 iPhone 只允许一个会话。不要同时启动多个 Appium 端口去抢同一台 WDA；Mac App 和 lan-web 应指向同一个 Appium。
- 只有本次实测的 iPhone 15（iOS 27.3）/Xcode 27.3 / Appium 3.9.0 / XCUITest 12.22.3 / WDA 16.17.6 组合被验证；其他 iOS 版本的网络配对和 WDA 启动行为可能不同。


## ECSDKFW 第 50 版的可选 iPhone 控制和双画面录制

1. 在 Mac 的 IOStest 根目录运行 `bash lan-web/start.sh`。如果已有旧服务，先退出旧进程，更新 server.py 后重启。配置了 `ios_config.json` 时，lan-web 会自动启动 Appium 并按需建立 Wi-Fi WDA 会话；未配置时保持原行为，需要保持 Mac 自动化工具打开并在录制/预览页点击一次建立 USB 会话。
2. Windows 打开 ECSDKFW 第 50 版，在 MCP 面板点击「配置 iPhone 远程地址」，粘贴 Mac 输出的完整地址（含 ?t= 令牌）。留空确认可移除配置。也可设置 ECSDK_IOS_URL（无路径和查询参数）及 ECSDK_IOS_TOKEN，环境变量优先。
3. 同一台 Windows 上使用第 50 版的 MCP 连接。stdio 客户端将启动程序改为第 50 版 EXE，参数为 --mcp-stdio。手动 HTTP 模式从新版复制连接配置。重新连接后检查 ios_status 和 ios_screen。使用 ios_observe，传入 instrument=1，可同时查看手机、仪表和控件。控件坐标是 iOS points，手势使用截图像素和 screen_id，截图 90 秒后过期。
4. 确认 Mac 和语音注入指向同一台手机。先让 ECSDK 仪表正常出画，再按原流程运行 iOS 语音测试。录制器并行探测手机首帧，在仪表初始化完成后最多额外等待 0.9 秒。成功时自动弹出双画面预览，关闭预览不影响录制。输出在 %LOCALAPPDATA%\ECSDKFW\reports\voice 对应用例的 recording.mp4。视频编码 10 fps，左侧按截图更新，最快约每 350 毫秒一张，实际受 Mac 和网络速度限制。
5. 未配置、认证失败、无会话或首帧超时，沿用仪表单录。连续三次获取手机帧失败时，左侧显示断连并继续录仪表，本轮不再重连。video.phone_status 标明 unavailable、disconnected 或 single_frame，phone_last_at 和 phone_lost_at 为可用的时间信息。缺少画面时不能认定手机 UI 通过。真仪表直连且无视频源的 physical 模式仍不录制。

**操作接口** 向 Mac 请求时用 X-Token 鉴权。新增 POST /api/element 支持 find、click、clear、wait_gone，传 strategy、value、可选 index 和 timeout。POST /api/doubletap 使用 fx、fy 比例坐标。POST /api/app 支持 current、launch、activate、terminate、state、keyboard_hide，其中应用操作传 bundle_id。操作完成后重新观察界面，超时先核对结果再决定是否重试。

**配置保护** 完整地址包含控制凭据。仅在可信测试局域网使用。GUI 将令牌保存在当前用户的 %LOCALAPPDATA%\ECSDKFW\ios_remote.json 明文文件中，不要随报告分发。


用 Windows 浏览器操作 Mac 上连接的 iPhone，并管理任务：**录制步骤、循环执行、查看进度和日志**。
不修改、不重启 Mac 端程序。

![任务管理](preview.png)

![执行结果](preview-run.png)

![添加步骤 / 控件定位 / 超时](preview-steps.png)

![从控件树选择](preview-inspector.png)

![单步执行](preview-single.png)

## 快速开始

1. USB 模式先在 Mac 端 App 的录制或预览页建立会话并保持打开。Wi-Fi 模式按上文填写无线配置。
2. 在 Mac 上启动：

   ```bash
   ./lan-web/start.sh
   ```

3. 终端会打印：

   ```text
   Windows 浏览器打开：http://192.168.8.112:8088/?t=xxxxxxxx
   ```

4. 在局域网 Windows 电脑的 Chrome / Edge 打开这个地址。

端口冲突：`PORT=8090 ./lan-web/start.sh`。

## 功能

### 控制
- 实时截图（约 1 帧/秒）、单击、滑动、长按。
- Home / 锁屏 / 音量 +- / 文字输入。
- 画面上操作即可，坐标自动映射到 iPhone 的 point。

### 任务
- 新建、保存、删除任务；分组、循环轮数。
- 步骤启用/禁用、上移/下移、删除、单独改延迟。
- 任务列表和步骤列表都存在网页端，刷新页面不丢。

### 录制
- 点「开始录制」，在左边画面上操作，步骤自动追加到当前任务。
- 支持：单击、滑动、长按、Home、锁屏、音量键。
- 自动记录操作间隔：第一步 1 秒，之后按实际间隔并限制在 0.3–5 秒，可在步骤行里改。
- 点「停止」结束录制；录制中请勿切换任务。

### 添加 / 编辑步骤
- 步骤卡片右上角「＋ 添加步骤」，或每行铅笔按钮编辑。
- 类型：单击、双击、长按（坐标或控件）、滑动、截图、等待、Home/音量/锁屏、启动/终止 App。
- 每步的「等待(秒)」= 执行完这一步后的停顿；「等待」类型的步骤则是单独等待一段时间。
- 控件定位：accessibility id / label / predicate / class chain / xpath，可填超时和匹配序号。
- 超时是**查找控件的最大等待时间**：找到就立即执行，不会固定等这么久；没找到才等到超时。
- 「找不到控件时回退到 X/Y」可勾选。勾选时超时后会按回退坐标点一下；不勾选则这一步失败，不会乱点。
- 「从控件树选择」读取当前页面，搜索 label/name/type，点一行自动填入定位和回退坐标。
- 截图：保存到 lan-web/screenshots/，执行后在进度区点「查看最近截图」。
- 单步执行：每行 ▶ 只跑这一步，不等待该步的 delay；结果显示在进度区和日志，行左侧变绿（成功）/红（失败）/黄（跳过）；截图步骤会出「查看最近截图」。整任务执行或录制中不能用。

### 执行
- 按任务轮数循环执行所有启用步骤，每一步执行完等待该步 delay。
- 实时显示循环/步骤/成功/失败/跳过、进度条和执行日志。
- 可随时「停止执行」；停止后会在当前步骤/等待结束后退出。
- 执行期间网页手动操作会被服务端拒绝（409），避免和任务交叉。

### 导入
- 「导入 Mac 端任务」会把 Mac 的 `tasks_data.json` 复制到网页任务列表。
- **只读 Mac 文件，不修改**；按任务 ID 去重，重复导入会跳过。
- 网页任务独立保存在 `lan-web/tasks_data.json`，不会写回 Mac。

## 支持的事件

| 场景 | 类型 |
| --- | --- |
| 执行 | 单击、双击、长按（坐标/控件）、滑动、截图、等待、Home、音量+、音量-、锁屏、启动 App、终止 App |
| 录制 | 单击、滑动、长按、Home、音量+、音量-、锁屏 |
| 导入但执行时跳过 | 图像识别、OCR、弹窗按钮、断言、自定义命令、事件组等 |

跳过的步骤会在日志里标 `SKIPPED：网页版暂不支持`，不会中断整轮执行。

## 工作原理

```text
Windows 浏览器
   │ HTTP（访问令牌）
   ▼
lan-web/server.py（独立进程，不改 App）
   ├─ 复用 Appium 会话或创建 Wi-Fi 会话（127.0.0.1:4723）
   ├─ 任务存储 tasks_data.json（网页独立）
   ├─ 录制：把点击/滑动/长按/按键追加为 TestEvent
   └─ 执行：按轮数循环下发 mobile: tap / dragFromToForDuration /
             touchAndHold / pressButton
```

Mac App 和 lan-web 通过 `~/Library/Application Support/iOSStressTestTool/session-create.lock` 串行创建无线会话。两端共享 `wireless-session.id` 作为候选 ID，使用当前 Appium 检查会话的 UDID、WDA 地址和窗口尺寸。过期 ID 会在下一次成功建连时覆盖。Mac 预览关闭时保留共享无线会话，lan-web 每分钟保活。

lan-web 优先检查已保存的会话，再尝试共享 ID 和 Appium 日志。Wi-Fi 模式需要同一目标的运行中 WDA 或可用的 Xcode 测试构建。断线测试和实测数据见[无线真机验证报告](../docs/wifi-verification-2026-12-31.md)。

本地单元测试运行 `(cd lan-web && python3 -m unittest test_wireless)`。真机回归运行 `python3 scripts/verify_lanweb_wireless.py --expect-device-transport localNetwork --duration 90`。脚本会操作“设置”“文件”和 App Store、创建后删除临时任务，最后停留在“设置”。请避开其他测试时段。

## API

POST 带 `X-Token` 头，GET 用 `?t=` 查询参数。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/status` | 设备/会话 + 录制/执行摘要 |
| GET | `/api/stream.mjpeg` | 共享 WDA 视频流，multipart/x-mixed-replace |
| GET | `/api/screen.png` | 当前屏幕截图 |
| GET | `/api/source` | 当前页面控件树（控件检查器用） |
| GET | `/api/screenshots/{name}` | 任务截图文件 |
| POST | `/api/tap` | `{fx, fy}`，0~1 归一化坐标 |
| POST | `/api/longpress` | `{fx, fy, duration}` |
| POST | `/api/swipe` | `{fromFx, fromFy, toFx, toFy, duration}` |
| POST | `/api/button` | `{name: home/lock/volumeUp/volumeDown}` |
| POST | `/api/type` | `{text}`，需手机输入框已聚焦 |
| GET | `/api/tasks` | 任务列表 |
| POST | `/api/tasks` | `{name, group, loopCount}` |
| PATCH | `/api/tasks/{id}` | 改名称/分组/轮数 |
| DELETE | `/api/tasks/{id}` | 删除任务 |
| POST | `/api/tasks/import-mac` | 导入 Mac 端任务 |
| POST | `/api/tasks/{id}/events` | 手动追加一步（可带 type/locator/x/y/delay/waitDuration/bundleIdentifier/allowFallback 等） |
| PATCH | `/api/tasks/{id}/events/{eid}` | 修改步骤（字段同上） |
| DELETE | `/api/tasks/{id}/events/{eid}` | 删除一步 |
| POST | `/api/tasks/{id}/events/{eid}/move` | `{direction: up/down}` |
| POST | `/api/tasks/{id}/events/{eid}/run` | 单步执行该步骤 |
| POST | `/api/record/start` | `{taskId}` |
| POST | `/api/record/stop` | 停止录制 |
| GET | `/api/record/status` | 录制状态 |
| POST | `/api/run` | `{taskId, loopCount}` |
| POST | `/api/run/stop` | 停止执行 |
| GET | `/api/run/status` | 执行进度 + 日志 |

## 限制

- Mac App 必须保持打开；App 退出后 Appium 也会退出。
- 和 Mac 端共用同一个会话，**Mac 端正在跑任务时不要用网页**，命令会交叉。
- 一台设备一个会话；网页同一时间只允许一个录制或一个执行（整任务或单步），服务端会返回 409。
- 单步执行不等待该步的 delay，也不执行前面的步骤；需要前置状态时先把手机停在对应页面。
- 控件超时只影响“没找到控件”时的等待；控件存在时会很快执行。关闭坐标回退后，控件没出现会失败，不会点击。
- 单步结果会替换进度区里的上一次运行记录。
- 画面是轮询截图，约 1 帧/秒；滑动是起点/终点模拟，不是真正的实时触控。
- 录制按当前设备坐标（390×844 pt）；换设备或横竖屏变化需要重录或改坐标。
- 双击目前会录成两次单击（网页手势没有做双击识别）；文字输入不录制。
- 截图只保存普通截图，不做模板对比；控件定位超时后回退坐标，没有回退坐标则失败。
- 控件树是当前页面快照；页面切换后点「刷新」重新读取。
- 「等待」类型是网页端扩展，不写回 Mac；其余支持的类型与 Mac 的 TestEvent 字段兼容。
- 没有生成 Mac 那种 HTML 报告，执行结果在页面日志里。
- 网页任务不会自动同步 Mac；只支持手动导入。

## 安全

- 服务默认监听 `0.0.0.0`，靠随机令牌保护；只适合可信局域网。
- 不要把 8088 映射到公网；跨办公点用 Tailscale/WireGuard。
- 令牌保存在 `lan-web/.token`（已 gitignore），重启后不变。
- WDA 的控制接口不使用 lan-web 令牌。只在可信网络中使用，避免对外暴露 8100 和 4723。

## 停止

前台启动用 `Ctrl+C`；后台启动可：

```bash
lsof -nP -iTCP:8088 -sTCP:LISTEN
# 确认是本项目服务后，使用 kill -TERM <PID>
```

日志在 `lan-web/.server.log`；链接和令牌在 `lan-web/.url`。

### macOS 代理、换网与 WDA 恢复

在本机的 `ios_config.json` 中可增加以下字段。填入目标手机已安装、签名有效的 WDA Runner 的完整 bundle ID，并保留该机的 `udid` 和 `wdaHost`（如 `iphone15.coredevice.local`）。修改配置后重启 lan-web。

```json
{
  "installedWdaRunner": "com.example.wda.xctrunner",
  "pairingProxyBypass": {
    "port": 7890,
    "services": ["Ethernet", "Wi-Fi"]
  }
}
```

- WDA 不可用时，lan-web 优先通过 devicectl 在指定 UDID 上启动已安装的 Runner。通过当前隧道 IP 探测，向 Appium 传递稳定的 CoreDevice 名称。直接启动失败时仍可使用 xcodebuild。若 XCTest 握手报 code 74，程序会重新查询设备，再尝试直接启动。
- 自动化方式见 `device.connectionType`。判断实际无线连接要同时检查 `device.transport=localNetwork`、`device.physicalConnectionType=wifi` 和 `device.tunnelState=connected`。使用 USB 隧道时物理连接显示 usb。无订阅时无需检查 stream.live。
- lan-web 直接访问 WDA 和 Appium。macOS 的配对服务还会读取系统代理。启用上述可选配置后，每轮间隔 15 秒，通过已配对目标的 Bonjour 名称和本地 IPv6 邻居表更新地址。仅接受能匹配到单一邻居的链路本地或唯一本地 IPv6。无需在配置中填写固定 IP。
- 仅对配置中使用 127.0.0.1 和指定端口的已开启 HTTPS 代理同步例外。它们是 macOS 系统级设置，对该网络服务上的所有应用生效。程序不切换代理，保留原有例外，在 `.pairing-proxy.json` 中记录自行添加的地址。发现新地址时替换旧记录，连续四次未发现时移除程序记录的例外。代理关闭时不写入。USB 模式或设置了 IOS_UDID 环境变量时不启动此维护线程。
- 换网后手机与 Mac 需要能相互访问，且局域网允许 Bonjour 和设备间通信。恢复期间可能暂时返回 503。确认状态、WDA 和 Appium 就绪后再继续操作，避免重复提交手势。
