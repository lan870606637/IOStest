# iPhone 无线真机验证 · 2026-12-31

## 测试环境和范围

- 目标为 iPhone15（iPhone 15，iPhone15,4，iOS 27.3），UDID 尾号 A01E，窗口 393 × 852 pt。Mac 另有一台配对设备，本次只操作目标手机。
- 上一会话在换线后继续，本次按数据线接 Windows 的现场条件测试。Mac 的 `idevice_id -l` 为空，目标在 `devicectl` 中为 `paired`、`connected`、`localNetwork`。这能验证 Mac 端无线链路，无法从 Mac 独立确认 Windows USB 枚举或 PCM、投屏、录音和双画面录像状态。
- 从 Mac 本机调用 8088 上与 Windows 相同的 HTTP 接口。Appium 3.9.0 使用本机 4723 端口，WDA 16.17.6 使用 `http://iphone15.coredevice.local:8100`。保留原有令牌，无需更改客户端请求路径。测试使用系统应用，未修改业务 App 和 Windows 服务。

## 复现方式

1. 首次在 Mac 上用 USB 配对，提前完成签名并成功启动一次 WDA。在 Xcode 确认设备可通过网络连接。
2. 在 `lan-web/ios_config.json` 指定目标 UDID、该设备的 CoreDevice 主机名和 8100 端口。Mac App 的设置中选择 Wi-Fi，填写相同的 UDID、主机和端口。Mac App 只连接运行中的 WDA，自动拉起由 lan-web 负责。
3. 将数据线接到 Windows，保持手机解锁、网络可用。先在项目根目录执行 `bash lan-web/start.sh`，再打开 Mac App。已运行时无需重复启动。
4. 使用原有 X-Token 请求 `/api/status`，确认 UDID 与 Windows USB 设备一致，连接方式为 wifi、物理链路为 localNetwork、WDA ready 且 Appium sessionActive。确认后开始操作。详见[连接说明](../lan-web/README.md)。
5. 回归命令为 `python3 scripts/verify_lanweb_wireless.py --expect-device-transport localNetwork --duration 90`。在独占操作时段运行，避免多个客户端同时发手势。

## 故障恢复

- 删除正在使用的 Appium 会话后，原截图请求在 15.36 秒后返回 HTTP 200，PNG 为 251928 字节。lan-web 建立新会话后，Mac 预览日志确认复用同一 ID。
- 通过 devicectl 仅终止目标手机的 WebDriverAgentRunner。首次恢复时，Mac 预览曾在 WDA 离线期间提前尝试建连。lan-web 通过 xcodebuild test-without-building 在无线链路上重启 WDA，原截图请求在 68.38 秒后返回 HTTP 200。随后增加了 Mac 端创建前的 WDA 就绪检查。
- 共享文件只保存候选会话 ID。复用前检查目标、WDA 地址和会话可用性。连接中断且操作是否执行不明时，不自动重发点击或输入。恢复期间调用方可能先超时，建议重新查询状态及画面再决定是否操作。

## 功能与稳定性

macOS Debug 构建通过。Python 单元测试 15 项通过，覆盖配置优先级、真机过滤、USB/Wi-Fi 区分、并发会话复用、目标不匹配、超时后不重发点击及隧道探测等。

无线回归 38 项通过，0 失败，0 跳过。Mac App 预览同时运行。回归后又为脚本增加了目标匹配和前置失败时停止操作的检查。

| 项目 | 实测结果 |
|---|---|
| 鉴权及设备状态 | 无令牌或错误令牌返回 401，正常状态返回 200，首尾设备及传输方式一致 |
| 截图及控件树 | 前三张 PNG 全部成功，初次读取 172 个节点 |
| 手势及输入 | 滑动后页面内容改变，点击“通用”进入子页面，坐标点击搜索框，输入 IOStest 后从控件树确认，再清空并复查 |
| 应用操作 | 启动“设置”和“文件”，查询状态、切换前台、终止“文件”并确认退出，回到主屏幕双击打开 App Store |
| 任务接口 | 创建临时任务、增加等待步骤、开始和停止录制、单步执行、删除临时任务均成功 |
| 90.73 秒截图 | 112/112 成功，平均 810 ms，中位数 534.4 ms，P95 2594.5 ms，最慢 5049.3 ms |
| 并发读取 | 前台应用和控件树交替查询 26/26 成功，平均 1538 ms |

平均采集频率为 1.23 帧/秒。结果来自同一会话下预览、截图和页面查询并发运行，不能据此保证实时视频帧率或长时间无人值守稳定性。Mac USB 模式保留，本轮未将线切回 Mac 复测。锁屏、整网中断、签名过期及 Windows 端的录制链路未在本轮验证。

## 最终版本复测

状态探测优化后重启 lan-web，复用了先前的无线会话。再次终止这台手机的 WDA，原截图请求在 59.59 秒后返回 200，PNG 为 252151 字节。Mac 预览日志确认接管新会话。整个恢复测试中本机 4723 的 Appium 进程没有重启。以上为两次实测，不能视为恢复时限。

## MJPEG 直连对比

在同一台 iPhone 的“设置”页面，Mac 预览保持运行。执行 `python3 scripts/measure_wda_mjpeg.py --seconds 30 --concurrent`，通过目标设备的配对隧道直连 WDA 9100 端口。每次交替查询前台应用或控件树后暂停 2 秒，不保存画面。

- 30 秒收到 286 张完整 JPEG，平均 9.53 帧/秒。首帧 204 ms，帧间隔中位数 89 ms，最大间隔 511 ms。JPEG 有效载荷约 7.27 Mbit/s。并发查询 11 次全部成功。
- 本机 WDA 源码默认目标为 10 帧/秒。MJPEG 连续发送独立 JPEG，不经过 Appium 单次截图队列。这里测量的是 Mac 接收速率，静态画面可以重复，帧间隔并非端到端延迟。两种测试时长和查询频率不同，不能直接推算动态页面或 Windows 编码后的结果。
- 推荐 Mac 维持一个上游流，向 Windows 提供受现有令牌保护的转发接口，并让录制端只取最新完整帧。原 PNG、控件树及操作接口继续用于检查和控制。以上数据来自直连测试。后续已增加 Mac 转发接口，Windows 客户端需单独接入。
