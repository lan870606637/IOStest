# 每次测试如何无线连接 iPhone

当前 Mac 项目目录为 `/Users/macmini/Desktop/IOStest`。目标为 iPhone15，UDID 尾号 A01E。Mac 与手机需要在允许设备互访的局域网内，Windows 能访问 Mac 的 8088 端口。

## 已经配对的手机

1. iPhone 的 USB 线接 Windows。解锁手机，保持亮屏并打开 Wi-Fi。Windows 先确认 USB 投屏和 PCM 正常。手机无需再接 Mac。
2. 在 Mac 终端确认设备和服务。目标手机应显示 connected 或 available (paired)。如果显示 unavailable，先按下方排障。

   ```bash
   cd /Users/macmini/Desktop/IOStest
   xcrun devicectl list devices
   lsof -nP -iTCP:8088 -sTCP:LISTEN
   ```

3. 如果 8088 没有本项目服务，执行 `bash lan-web/start.sh` 并保持终端运行。已有服务就直接复用。当前配置文件为 `lan-web/ios_config.json`，模式 auto，目标 UDID 为 `00008120-000C10E61E50A01E`，主机 `iphone15.coredevice.local`，WDA 端口 8100，Appium 地址 `http://127.0.0.1:4723`。不改 .token，不另设 LAN_TOKEN。
4. 需要 Mac 预览时再打开 IOStest，在设置中选择 Wi-Fi，填写同一 UDID、主机、端口，设备列表选 iPhone15。只用 Windows 端时可以不开 Mac 预览。
5. 在另一个终端进入项目目录，检查无线状态和视频流。首次拉起 WDA 可能需要一分钟以上。返回 503 时等待设备恢复后再试。

   ```bash
   cd /Users/macmini/Desktop/IOStest
   curl -sS -H "X-Token: $(cat lan-web/.token)" http://127.0.0.1:8088/api/status | python3 -m json.tool
   python3 scripts/measure_wda_mjpeg.py --relay --seconds 30 --concurrent
   ```

6. 确认设备 UDID 与 Windows USB 枚举一致、连接方式 wifi、物理链路 localNetwork、WDA ready、Appium sessionActive。让 Windows 使用原有控制台地址和令牌打开视频流。结束后关闭拉流连接即可，无需重置配对或令牌。

## 首次配对或无法恢复时

- 首次配对安排在 Windows 测试开始前。用数据线将 iPhone 接入 Mac，解锁并信任电脑，开启开发者模式。在 Xcode 的 Devices and Simulators 中选中手机，完成配对，若有 Connect via network 选项则启用。用有线模式先成功启动一次已签名 WDA。
- 拔掉 Mac 数据线，确认 Xcode 仍能发现目标，再将 USB 接回 Windows。换手机时必须同步更新 Mac App 和 lan-web 的 UDID、主机名。主机名从 `xcrun devicectl list devices --json-output -` 对应设备的 localHostnames 获取。
- unavailable 表示 Mac 当前无法到达手机，即使 paired 也不能拉流。检查手机解锁状态、Wi-Fi、Mac 网络、网络隔离、IPv6 和组播。可重新打开手机 Wi-Fi 后回到 Xcode 设备列表。若仍不可达，在不影响 Windows 测试的时段重新接 Mac 检查配对和签名。
- 401 时核对原令牌。503 时检查手机状态、WDA 进程和 9100 视频端口。普通控制接口可用但视频不可用时，确认 Xcode 配对隧道是 connected 且有 tunnelIPAddress。Windows 只访问 8088。
