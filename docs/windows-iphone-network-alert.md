# Windows ECSDKFW 需求：Mac 无法连接 iPhone 时的网络提示

## 建议弹窗

**Mac 暂时无法连接 iPhone**

Windows 已连接 Mac 服务，但 Mac 暂时找不到目标 iPhone。请确认 Mac 和 iPhone 在同一个可互通的局域网内。

如果 iPhone 连着「test 5g」，请打开 Mac 的 Wi-Fi 并连接「test 5g」。Mac 可以同时保留有线连接。若已连到同一网络，请解锁手机并检查 Xcode 配对。

正在自动重连，恢复后此提示会自动关闭。

**按钮**　立即重试　｜　暂时关闭

以上第二段为本次现场示例。通用版本使用“请将 Mac 的 Wi-Fi 连接到 iPhone 当前使用的无线网络，或确认 Mac 有线网络能访问该手机”。仅在已知现场网络名时展示具体名称。不要硬编码 SSID、IP 或要求 Mac 必须开启 Wi-Fi。

## 触发和恢复规则

使用现有 X-Token 请求 `GET /api/status`。收到 HTTP 503 也要读取 JSON。建议按以下优先级处理。

| 判定 | Windows 行为 |
|---|---|
| HTTP 401 | 单独提示鉴权失败，保留原令牌。 |
| 无 HTTP 响应、连接拒绝或超时 | 后台重试。持续失败提示检查 Mac 服务地址、8088 和网络，不能认定手机离线。 |
| Windows USB 未识别目标手机，或 USB UDID 与接口返回的目标 UDID 不一致 | 单独提示 USB 未连接或设备不匹配，禁止向错误设备发送操作。 |
| HTTP 503 且 `device.tunnelState=unavailable` 或 `code=device_offline` | 显示上面的网络提示。旧版缺少隧道字段时，要求同时满足 503、`code=no_session`、`device.connectionType=unknown`、`device.transport=null` 和 `wda.ready=false`。 |
| 隧道正在建立、`code=tunnel_pending`，或隧道已连接但 WDA / Appium 未就绪 | 显示“正在恢复自动化会话”，继续轮询。仅凭 503、no_session 或 stream.live=false 不弹网络提示。 |
| HTTP 200、`ok=true`、UDID 匹配、`device.connectionType=wifi`、`device.transport=localNetwork`、`wda.ready=true`、`appium.sessionActive=true` | 自动关闭提示，恢复操作。录像仍在进行时重新订阅 MJPEG，收到新帧后再恢复画面。 |

建议连续两次满足网络提示条件再弹窗。同一次断线只弹一次，关闭后保留状态栏提示。后台按 1、2、4、8 秒退避，之后每 8 秒重试。状态查询建议单次超时 25 秒，串行异步执行，避免阻塞 UI 或堆积请求。“立即重试”可跳过等待，已有请求时复用该请求。断线时停用手机自动化、清除过期画面，保留独立的 USB 投屏和音频采集，不重放点击或输入。

## 现场复现与验收

2026 年 12 月 31 日，iPhone 15 连接「test 5g」。Mac 有线地址为 `192.168.8.112`，Wi-Fi 地址为 `192.168.99.215`。现场有线网和「test 5g」属于不同局域网，单走有线网络时 Mac 无法发现手机。Windows 能访问 Mac 的 8088，并不代表 Mac 能访问 iPhone。不同网段本身不足以判断是否互通。

1. 保留 Mac 有线网络，关闭 Mac Wi-Fi，iPhone 保持连接「test 5g」。17:55 Mac 本机请求有线地址的状态接口，11.2 秒后收到 503、no_session。CoreDevice 显示 unavailable。Windows 应按上述条件弹窗。
2. 让 Mac 重新连接「test 5g」，保留有线网和 7890 代理。18:00:32 自动同步代理例外，18:00:53 自动重建 Appium 会话。恢复期间首次状态查询耗时 19.14 秒，最终返回 200。截图和连续三帧 MJPEG 均成功。Windows 应自动关闭提示，服务地址和令牌不变。
3. 无视频订阅时验证 `stream.live=false` 不触发弹窗。模拟 401、单次超时、UDID 不一致及 WDA 启动中，确认不会误报局域网问题。

上述实测来自 Mac 端。Windows 弹窗和自动关闭仍需在 ECSDKFW 中实现及验收。
