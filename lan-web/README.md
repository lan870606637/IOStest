# LAN Web 控制台（任务版）

## ECSDKFW 第 50 版的可选 iPhone 控制和双画面录制

1. 在 Mac 的 IOStest 根目录运行 `bash lan-web/start.sh`。如果已有旧服务，先退出旧进程，更新 server.py 后重启。保持 Mac 自动化工具打开，并在录制/预览页点击一次建立 Appium 会话。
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

1. Mac 端 App 保持打开，并且至少建立过一次自动化会话（打开「录制/预览」页点一下画面，或执行一次任务）。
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
   ├─ 复用 Mac App 已建立的 Appium 会话（127.0.0.1:4723）
   ├─ 任务存储 tasks_data.json（网页独立）
   ├─ 录制：把点击/滑动/长按/按键追加为 TestEvent
   └─ 执行：按轮数循环下发 mobile: tap / dragFromToForDuration /
             touchAndHold / pressButton
```

一台 iPhone 同时只能有一个 WDA/Appium 会话。服务不新建会话，只作为第二个客户端复用 Mac App 的会话，并每分钟发一次轻量命令防止会话超时。

App 会话发现：优先读 `lan-web/.last_session`，失效后从 App 的 Appium 日志里找最近的会话。

## API

POST 带 `X-Token` 头，GET 用 `?t=` 查询参数。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/status` | 设备/会话 + 录制/执行摘要 |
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
- 注意：Mac 上 WDA 的 8100 端口目前对所有网卡开放且无鉴权，建议后续单独收敛。

## 停止

前台启动用 `Ctrl+C`；后台启动可：

```bash
lsof -ti tcp:8088 | xargs kill
```

日志在 `lan-web/.server.log`；链接和令牌在 `lan-web/.url`。
