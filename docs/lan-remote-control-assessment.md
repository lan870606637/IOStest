# 局域网 Windows 远程使用评估

- 日期：2026-11-13
- 评估对象：IOStest（macOS SwiftUI 客户端 + Appium/XCUITest + go-ios）
- 目标形态：Mac mini 当设备主机，局域网内 Windows 电脑操作同一台 iPhone
- 结论：**可行，但不是开箱即用**。iPhone 必须留在 Mac 上，Windows 只能当控制端：
  - 用现有 App + 远程桌面：**今天就能用**（机器上已常驻 UU 远程）
  - Windows 浏览器直接操作手机：**需要新增局域网服务层**，MVP 约 5–8 人日，生产可用约 2–3 周

## 1. 实测依据（2026-11-13 12:43）

| 项 | 实测 | 影响 |
| --- | --- | --- |
| 主机 | Mac mini M1 / 8 GB / macOS 26.3.1 | 单设备够用，多设备并发不够 |
| 网络 | en0 千兆，192.168.8.112/22 | 局域网带宽充足 |
| 防火墙 | 关闭；SSH 22 开放；屏幕共享 5900 未开 | 加服务后需要重新做访问控制 |
| 电源 | sleep 0（不睡），displaysleep 10；UU 远程持有防休眠断言 | 已具备常驻条件 |
| App | 正在运行（Debug 构建，pid 29612） | 当前是单机 GUI 形态 |
| iPhone | iPhone 12 / iOS 17.6.1，开发者模式已开 | 真机链路已通（文档 P5 已过时） |
| WDA | 16.17.6，已签名，bundle `com.jinyuan.iostest.wda`，team `4Y8SL499G6` | 真机自动化可用 |
| 证书 | Apple Development 有效期至 2027-11-13 | 付费团队，非 7 天免费证书 |
| Appium | 3.9.0，只监听 `127.0.0.1:4723` | 本机安全，但外部不可用 |
| WDA 端口 | node 监听 `*:8100`（所有网卡） | **局域网可直接访问且无鉴权**（见 §7） |
| 截图 | 1,304,738 B PNG / 约 240 ms | 约 4 fps 上限，需压缩成 JPEG |
| 代码 | 8,321 行 Swift；单设备单会话；无任何 HTTP/WS 服务端 | 需新增服务层 |
| 数据 | `~/Library/Application Support/iOSStressTestTool`（808 MB，3 个任务 / 13 份报告） | 服务端可直接复用这些目录 |

关键代码事实：

- `DeviceSessionManager.shared` 是进程内 actor，一台设备只复用一个 Appium 会话（`iOSStressTestTool/Services/Automation/DeviceSessionManager.swift:7`）。
- 预览的点按/滑动/截图逻辑目前写在 `ScreenPreviewView` 里（`iOSStressTestTool/Views/ScreenPreviewView.swift:317`），服务端要复用得先抽成控制器。
- 自动化核心可以脱离 SwiftUI 单独编译：`scripts/smoke-p3.sh` 用 `swiftc` 把 Models + Services 全套编成 CLI，说明 headless 服务端可行。
- 项目目前没有任何 `NWListener` / Vapor / WebSocket 代码，只有 Appium 客户端用的 `URLSession`（`iOSStressTestTool/Services/Automation/AppiumClient.swift`）。

## 2. 三种“能用”的边界

### 2.1 Windows 直接连 iPhone 操作：不可行

- WDA 必须在 macOS 上用 Xcode 编译并签名安装，Windows 没有 Xcode，也没有 USB 设备访问。
- XCUITest driver 的真机链路依赖 WDA 生命周期；Windows 即便连远程 WDA，也必须由 Mac 持续维持，iPhone 重启/掉线即断。
- Appium 官方把 XCUITest 真机支持放在 macOS 上，Windows 只能作为 Appium 客户端。

**结论：Mac 永远是设备主机，Windows 不可能脱离 Mac。**

### 2.2 远程桌面：今天可用（0 代码）

- 机器上已装 UU 远程且常驻；Windows 装客户端连进来即可使用完整 App。
- 限制：整台 Mac 桌面被接管；同一时间只能一人操作；画质/延迟；与 Mac 本地使用者冲突。
- 适合先验证业务流程，不适合多人协作。

### 2.3 局域网 Web 控制台：推荐

- Windows 只装浏览器，直接看手机画面、点按、跑任务、看/下报告。
- 需要新增服务层，但可复用现有执行器、会话管理、截图、报告。

## 3. 方案对比

| 方案 | 改动 | Windows 端 | 并发 | 安全 | 结论 |
| --- | --- | --- | --- | --- | --- |
| A. 远程桌面（UU 远程/屏幕共享） | 0 | 远程桌面客户端 | 1 人 | 依赖远程工具账号 | 今天就能用，先验收 |
| B. App 内置 LAN Web 控制台 | 5–8 人日 MVP | 浏览器 | 1 驱动 + N 观察 | 需自建鉴权 | **推荐** |
| C. 只暴露 Appium（Inspector/脚本） | 0.5–1 天 | Appium Inspector 或自写脚本 | 1 人 | 需 SSH 隧道或反代 | 临时方案 |
| D. 重写 Windows 原生客户端 | 3–5 周 | 安装包 | 同 B | 同 B | 不推荐（iPhone 仍在 Mac） |

方案 C 的低风险做法：保持 Appium 只监听 127.0.0.1，Windows 用 SSH 隧道 `ssh -L 4723:127.0.0.1:4723 macmini@192.168.8.112`，本机再跑 Appium Inspector/脚本。注意它会和 Mac GUI 抢同一个 WDA 会话，两者不能同时用。

## 4. 推荐架构

```text
Windows Chrome/Edge
   │  HTTP + WebSocket（token 鉴权）
   ▼
Mac 上的 LAN 服务（与 GUI 同进程，或 GUI 退出后独占）
   ├─ 鉴权 / IP 白名单 / 审计
   ├─ 控制权租约（1 个驱动者，N 个观察者）
   ├─ 复用 EventExecutor / DeviceSessionManager.shared / ScreenshotService / ReportGenerator
   ├─ Appium 127.0.0.1:4723 ── usbmuxd/USB ──> iPhone(WDA)
   └─ Application Support 下的 tasks/reports/screenshots
```

三个关键决策：

1. **进程模型**：服务必须与 GUI 在同一个进程，或者干脆让服务独占、GUI 退出。因为一台 iPhone 只能有一个 WDA/Appium 会话，两个进程会互相抢会话。
2. **屏幕流**：实测一帧 1.3 MB / 240 ms，PNG 直接推流最多约 4 fps 且占带宽；应转 JPEG（质量 70 左右，约 100–200 KB/帧），推 3–5 fps，动作后立即补一帧。
3. **控制权**：同一时刻只允许一个 Windows 客户端驱动手机，其他人只读；执行任务期间锁设备，避免“有人点屏幕、有人跑脚本”。

## 5. 改造清单与工作量（1 名熟悉 Swift 的开发）

| # | 工作 | 估时 |
| --- | --- | --- |
| 1 | 服务骨架（Network.framework NWListener 或 Vapor/Hummingbird）、REST + WS、静态页 | 2 人日 |
| 2 | 鉴权（token/账号）+ IP 白名单 + 操作审计 | 1–2 人日 |
| 3 | 屏幕 JPEG 流 + 点按/滑动/长按/按键/输入（坐标复用 CoordinateAdapter） | 2–3 人日 |
| 4 | 任务 CRUD + 执行/停止 + 报告/截图下载 | 3–4 人日 |
| 5 | 控制权租约 + 断线重连 + 设备/进度广播 | 2–3 人日 |
| 6 | LaunchAgent 常驻、健康检查、崩溃重启、日志轮转 | 1–2 人日 |

- **MVP（能看、能点、能跑任务、能看报告）**：约 5–8 人日。
- **生产可用（多客户端、鉴权、自愈、审计）**：约 2–3 周。

## 6. 硬前置条件

- [ ] Mac 常开且不休眠（当前 sleep=0；断电/重启后需自动登录，FileVault 会挡在登录界面）。
- [ ] iPhone 保持 USB 连接、已“信任此电脑”、开发者模式开启（已满足）。
- [ ] WDA 签名有效（当前证书到 2027-11-13；设置页已有“重装 WDA”入口）。
- [ ] Windows 与 Mac 同网段或路由可达（当前 192.168.8.0/22；Wi-Fi 需关闭 AP 隔离）。
- [ ] 若跨办公点/跨局域网：优先用 Tailscale/WireGuard 组网，**不要**做公网端口映射。
- [ ] 防火墙按端口放行新服务，同时限制 4723/8100 只允许本机。
- [ ] 单 iPhone = 单会话，多人使用必须串行/仲裁。

## 7. 风险与对策

| 风险 | 级别 | 对策 |
| --- | --- | --- |
| WDA 8100 对局域网开放且无鉴权（实测 `http://192.168.8.112:8100/status` 可直接访问并返回 sessionId） | **高** | 用 pf 限制 8100 仅 lo0，或把 Mac 放到受控网段；新服务不要复用 8100 |
| 手机屏幕可能含验证码/聊天等敏感信息 | **高** | token + IP 白名单 + 审计日志；按人发权限 |
| 多人抢同一台设备 | **高** | 控制权租约，任务执行期间锁设备 |
| iPhone 断线/重启/锁屏导致 WDA 掉线 | 中 | 服务端健康检查 + 自动重建会话 + 重装 WDA |
| 8 GB 内存 + Xcode 构建 | 中 | WDA 预构建并复用；只允许 1 个设备会话 |
| 冷启动 WDA 约 9 分钟，首次建会话约 30 秒 | 中 | 设备连接后预热会话，前端显示“连接中” |
| 多客户端同时写 tasks_data.json | 中 | 服务端单写者 + 版本号/乐观锁 |
| 网页坐标映射与缩放 | 中 | 复用 CoordinateAdapter，图片尺寸→point，处理黑边 |
| 跨网段/AP 隔离 | 中 | 先验证 ping/端口；跨网点上 Tailscale |
| macOS 本地网络隐私提示 | 低 | 首次启动时允许 |

## 8. 建议实施顺序

0. **今天**：用 UU 远程跑一遍真实业务，确认“Windows 操作手机”的验收标准；同时把 8100 收敛掉。
1. **1–2 天**：在现有 App 里加最小服务：`GET /api/screen.jpg` + `POST /api/tap` + `GET /api/health`，Windows 浏览器验证延迟与坐标。
2. **3–5 天**：任务列表/执行/停止/报告下载 API + 单页前端。
3. **1 周**：鉴权、控制权、断线重连、LaunchAgent、审计。
4. **后续**：多设备、任务队列、CI 触发（HTTP API）。

## 9. 尚未验证

- 真实 Windows 机器到 Mac 的连通性（本机已用局域网 IP 自测 200 OK）。
- Windows 浏览器下的拖拽/长按手势与坐标映射。
- 多客户端并发与断线重连行为。
- 证书描述文件在手机上的实际到期日（证书本身到 2027-11-13）。
