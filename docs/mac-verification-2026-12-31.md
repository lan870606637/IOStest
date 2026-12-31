# Mac 端真机验证报告（2026-12-31）

## 1. 结果摘要

- 代码已拉取到 `main` 最新提交 **888b54d**（包含本次 ECSDKFW 新增的 `/api/element`、`/api/app`、`/api/doubletap`）。
- 本地无未提交修改；**本次未修改 `lan-web/server.py` / `README.md`，无需向 Windows 回同步服务端代码**。
- iPhone 真机自动化会话已建立并保持运行：
  - 设备：iPhone15（`iPhone15,4`），iOS 27.3（24C69），393×852 pt
  - Appium 3.9.0（XCUITest driver 12.22.3，WDA 16.17.6）
  - Session：`4cd88689-081d-45c9-a2ad-dd17287b726b`
- 连接地址（含令牌）：<http://192.168.8.112:8088/?t=pvNjjqbFFfW5>
- lan-web：PID 10588，监听 0.0.0.0:8088；Appium：127.0.0.1:4723；WDA 代理：127.0.0.1:8100。
- 真机 API 回归：**85 / 86 通过**，唯一失败为 `POST /api/app {"action":"keyboard_hide"}` 在“设置”搜索框场景下的 WDA 限制（详见第 4 节）。

## 2. 为连通真机做的环境升级/修复

新 iPhone 原为 iOS 27.3，而 Mac 原为 macOS 26.3.1 + Xcode 26.6，Xcode 无法识别该设备（`xcodebuild -showdestinations` 无真机，Appium 错误码 70 / 65）。已按确认执行：

1. 升级 macOS：**26.3.1 → 26.7.5**。
2. 升级 Xcode：**26.6 → 27.3（27C47）**，并接受 Xcode 许可协议。
3. 在 Xcode 登录 Apple ID 后，重新构建并自动签名 WDA，使描述文件包含新手机 UDID `00008120-000C10E61E50A01E`；新描述文件：`2053b8a0-b8fa-4ba0-b9c4-d65865fa8a83.mobileprovision`。
4. 在 iPhone 上信任开发者证书。
5. 重新启动 lan-web 与 Mac 端 iOS 压测工具 App；Appium 启动在 4723。

说明：这些都是本机环境/运行时操作，Mac App 和 `lan-web` 的源码未改动。

## 3. API 验证结果（真机 iPhone15）

覆盖 86 项检查（含正向、负向校验），逐项通过 85 项。

### 新增接口

| 接口/操作 | 结果 |
| --- | --- |
| `POST /api/element` find：label / accessibility_id / predicate / class_chain / xpath | 全部成功并返回 rect |
| `POST /api/element` find 不存在的控件（超时） | `matched:false, found:false`，符合预期 |
| `POST /api/element` click（点击“通用”） | 成功跳转页面 |
| `POST /api/element` wait_gone（控件消失 / 超时仍在） | 两种语义均正确 |
| `POST /api/element` clear（清空设置搜索框） | 成功，搜索框值恢复 |
| `POST /api/element` 非法 action/value/strategy（含 point） | 均返回 400 |
| `POST /api/app` current | 返回 `bundleId` |
| `POST /api/app` launch / activate / terminate | 均成功 |
| `POST /api/app` state | 运行中 3/4，终止后 1 |
| `POST /api/app` keyboard_hide | 无键盘时成功；设置搜索框键盘失败（见第 4 节） |
| `POST /api/app` 未知 action / 缺失或非法 bundle_id | 返回 400 |
| `POST /api/doubletap` | 成功双击主屏幕“文件”图标并打开 Files（`com.apple.DocumentsApp`） |
| `POST /api/doubletap` 非法/缺失坐标 | 返回 400 |

### 既有接口

全部通过：`GET /`、`/api/status`、`/api/screen.png`、`/api/source`、`/api/tasks`、`/api/record/status`、`/api/run/status`、`/api/screenshots/{name}`（含 404 检查）、`/api/tap`、`/api/longpress`、`/api/swipe`、`/api/button`（home / volumeUp / volumeDown / 非法键）、`/api/type`、任务创建/修改/删除、事件增删改/上下移动、单步执行、录制开始/停止/追加步骤、整任务执行、停止执行、`/api/tasks/import-mac`（测试后已清理导入的临时任务，原 4 个网页任务保留）。鉴权：无令牌/错误令牌 401，`?t=` 与 `X-Token` 均可。

## 4. 唯一失败项与已知兼容性问题

### 4.1 `keyboard_hide` 在设置搜索框失败（WDA 限制，未改代码）

真机调用 `/api/app {"action":"keyboard_hide"}` 时，若键盘来自“设置”搜索框，WDA 返回：

> `Did not know how to dismiss the keyboard. Try to dismiss it in the way supported by your application under test.`

无键盘或可收起场景（模拟器无键盘、真机无键盘）调用返回 `{"ok":true,"result":null}`。WDA 的 `hideKeyboard` 仅尝试其支持的收起键/手势；设置搜索框没有它识别的 Done/Return 键，因此失败。为避免在任意 App 中误按“搜索/发送/完成”产生副作用，服务端未做自动按键回退，建议 Windows 端将 `keyboard_hide` 视为可失败操作，失败后重新观察界面或使用 App 自身的取消/关闭控件。

### 4.2 Xcode 27 下 `devicectl` 会把模拟器列入设备列表（Mac App 日志已观察到）

Mac App 调用 `xcrun devicectl list devices` 时，Xcode 27 的输出新增 `simulated` Fidelity 行（iPhone 17 / 17 Pro 模拟器）；App 日志误记为“devicectl 发现 N 台真机”。真机仍能通过 libimobiledevice 被发现并正确选中，本次不影响测试。建议后续在 Mac App 的 devicectl 解析中过滤 `Fidelity == simulated` 或只保留 physical 设备。**本次未修改 Swift 代码。**

### 4.3 Appium 重启端口提示（操作注意）

若旧 Appium 未退出、4723 仍被占用，Mac App 会把 Appium 启动到 4724，而 lan-web 默认连接 4723，导致 `/api/status` 报 `appium_down`。本次通过彻底退出旧 Appium 再启动 Mac App 解决（当前 4723 正常）。后续重启请先确认 4723 已释放，或同时确认 lan-web 的 `APPIUM_URL` 配置。

## 5. 连续截图性能（真机，含并发操作）

测试方式：单线程连续请求 `GET /api/screen.png` 75 秒；同时另一个线程每 2 秒交替执行：

- `POST /api/tap`（安全边缘坐标）
- `POST /api/swipe`（设置列表内滑动）
- `POST /api/element` find（查找“设置”控件）

### 截图指标（实际耗时 76.29 秒）

| 指标 | 结果 |
| --- | --- |
| 请求总数 / 成功 / 失败 | 151 / 151 / 0 |
| 失败率 | 0% |
| 实际帧率（成功帧/秒） | **1.98 fps** |
| 平均耗时 | **505.1 ms** |
| P50 | 265.7 ms |
| P95 | **2499.9 ms** |
| P99 | 3038.2 ms |
| 最小 / 最大 | 118.8 ms / 3870.1 ms |
| 平均截图大小 | 486 KB（合计约 73.5 MB） |

### 并发操作（全部成功）

| 操作 | 次数 | 平均耗时 | 最大耗时 |
| --- | --- | --- | --- |
| tap | 12/12 | 1340.7 ms | 1488.3 ms |
| swipe | 11/11 | 2753.7 ms | 4052.0 ms |
| element find | 11/11 | 814.0 ms | 999.9 ms |

结论：75 秒连续截图零失败；截图与点击/滑动/查控件并发时都能正常完成。P95 较高（约 2.5 秒）主要来自 HUB 的串行锁：截图与动作/查找争用同一个 Appium 会话，动作执行期间截图会等待（最大 3.87 秒）；非争用时的中位截图耗时约 266 ms。

## 6. WDA MJPEG 条件检查

- WDA 16.17.6 内置 `FBMjpegServer`，WDA 在设备 9100 端口提供 `multipart/x-mixed-replace` MJPEG 流。
- 真机实测（临时用 `go-ios forward 9102 → 设备9100`，现已停止转发）：3 秒收到 **28 帧（约 9.33 fps，平均 91 KB/帧，JPEG）**。
- 模拟器实测：3 秒 26 帧（约 8.67 fps，平均 111 KB/帧）。
- **当前真机 Appium 会话未启用 MJPEG 转发**：Appium 日志明确提示本机 9100 已被 `llama-server` 占用，无法把设备 9100 转发到本地 9100；当前 Mac App 建立会话时也没有传 `appium:mjpegServerPort`。
- 结论：WDA 具备 MJPEG 能力，瓶颈在 Mac 本机端口与应用会话配置。若后续需要 MJPEG，可在 Mac App 会话能力里设置 `appium:mjpegServerPort`（如 9101，避开 127.0.0.1:9100 的 `llama-server`）；`appium-webdriveragent` 会把该端口通过 `MJPEG_SERVER_PORT` 传给 WDA，Appium 负责本地转发。当前 lan-web 只暴露截图接口 `/api/screen.png`，ECSDK 当前截图双录流程无需改服务端。

## 7. 测试后运行状态

- lan-web 继续运行：<http://192.168.8.112:8088/?t=pvNjjqbFFfW5>（本机与局域网访问均 HTTP 200）。
- Mac 端 App 继续运行；Appium/WDA 会话有效；网页任务仍为原来的 4 个。
- 临时 MJPEG 转发进程已停止；无 9102 监听。
- 仓库 HEAD 仍为 `888b54d`，源码无改动；仅新增本报告文件（未提交/推送）。
