# Windows ECSDKFW 接入说明

## 连接参数

| 项目 | 当前测试环境 |
|---|---|
| Mac 服务地址 | `http://192.168.8.112:8088` |
| 目标手机 | iPhone 15，UDID `00008120-000C10E61E50A01E` |
| 鉴权 | 所有 API 复用现有 `X-Token`，值与原控制台链接中 `t` 的值相同 |
| 新增录像源 | `GET /api/stream.mjpeg` |
| 状态 | `GET /api/status` |
| 原有截图和操作 | 继续使用 `/api/screen.png`、`/api/source`、`/api/element`、`/api/tap`、`/api/swipe`、`/api/app` 等 |

只需要接入 Mac 的 8088 端口。Mac 负责通过配对隧道连接手机上的 WDA。Windows 继续用 USB 投屏、注入 PCM、采集日志和音频。保留原有令牌和调用方式，无需生成第二个令牌。若 Windows 已有 ECSDK_IOS_TOKEN，直接复用。需要核对时由测试负责人单独提供 Mac 上 lan-web/.url 内的链接。令牌按内部凭据管理，避免写进公开仓库、日志和报告。固定 IP 前请给 Mac 做 DHCP 地址保留。

## 开发改动

断线提示、误报处理和验收步骤见 [Mac 无法连接 iPhone 时的网络提示](windows-iphone-network-alert.md)。

1. 开始测试或恢复连接时请求状态。HTTP 200 且 `ok=true` 后，先比对 `device.udid` 与当前 Windows USB 投屏手机的 UDID。使用 USB 枚举值，不能仅比较机型或名称。无线测试核对 `device.connectionType=wifi`、`device.transport=localNetwork`、`wda.ready=true` 和 `appium.sessionActive=true`。任一不符时停用手机操作与合成画面，保留仪表和语音测试。
2. 将录像用的 PNG 轮询改成一个后台长连接。带上原 X-Token，要求 HTTP 200 和 `Content-Type: multipart/x-mixed-replace; boundary=iosframe`。使用流式响应，避免等整个响应结束。首帧等待建议 12 秒，录像主线程不等待。首帧到达前显示未连接。
3. 按 MIME 分界线 `--iosframe` 逐帧读取。每帧有 `Content-Type: image/jpeg`、`Content-Length: N` 和空行，随后精确读取 N 个 JPEG 字节，再读 CRLF。网络分块不等于帧边界。建议限制单帧 16 MB，丢弃损坏帧。可用现有的 JPEG 解码器，或支持自定义请求头的 MJPEG 解复用器。
4. 用容量为 1 的缓冲区保存最新完整帧和本机单调时钟接收时间。按原录像时钟合成，建议 10 FPS，按比例缩放、留黑边。帧龄超过 2 秒显示断连标记，不能把旧帧当成操作成功的证据。保留原双画面布局和音频时间轴。AI 判断、坐标换算和 screen_id 继续取原 PNG 及控件树，避免把视频像素直接作为点击坐标。
5. 长连接无帧超过 15 秒、EOF 或 503 时释放连接，按 1、2、4、8 秒退避，重连前重新核对状态和 USB 设备。收到 401 时提示核对现有令牌，不刷新令牌。USB 设备切换时立即清空旧帧并重新校验。停止录像时关闭响应和后台读取线程。掉线不重复发送点击或输入。
6. `/api/status` 新增 `stream.clients`、`stream.live` 和 `stream.upstreamConnectionsTotal`。无订阅时 live 为 false，不能把它作为首次拉流的前置条件。上游计数是当前 Mac 服务进程的累计值。

## Windows PowerShell 联调

已配置原有环境变量 ECSDK_IOS_TOKEN 时可直接运行。若令牌只存放在 ECSDKFW 内，请使用同一个值在当前终端临时配置该变量。

```powershell
$base = 'http://192.168.8.112:8088'
$headers = @{ 'X-Token' = $env:ECSDK_IOS_TOKEN }
$status = Invoke-RestMethod -Uri "$base/api/status" -Headers $headers -TimeoutSec 25
$status.device
$status.wda.ready
$status.appium.sessionActive
if ($status.device.udid -ne '00008120-000C10E61E50A01E') { throw 'UDID mismatch' }
curl.exe --max-time 10 --silent --show-error --dump-header - --output NUL --write-out "HTTP %{http_code} bytes=%{size_download}" -H "X-Token: $env:ECSDK_IOS_TOKEN" "$base/api/stream.mjpeg"
```

命令主动在 10 秒后断开，持续传输时 curl 返回 28 属于预期。核对 HTTP 200、multipart 响应头和持续增长的字节数。正式验收需要在 Windows 录制并回放，检查手机画面动态变化、仪表和声音同步，再验证断网后语音链路不中断、恢复后回到同一 UDID。
