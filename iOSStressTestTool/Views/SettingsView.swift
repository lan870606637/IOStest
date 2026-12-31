import SwiftUI
import AppKit

// MARK: - 设置视图
struct SettingsView: View {
    @StateObject private var config = AppConfig.shared
    @State private var environmentChecks: [HostEnvironmentCheck] = []
    @State private var appiumState = "未启动"
    @State private var wdaStatus = ""
    @State private var wirelessCheckStatus = ""

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                Text("设置")
                    .font(.title.bold())
                    .padding(.bottom, 8)

                // 设备设置
                GroupBox("设备设置") {
                    VStack(alignment: .leading, spacing: 12) {
                        settingRow("默认屏幕宽度", value: $config.defaultScreenWidth, range: 320...1366)
                        settingRow("默认屏幕高度", value: $config.defaultScreenHeight, range: 480...1366)
                        settingSlider("截图刷新间隔", value: $config.screenshotRefreshInterval,
                                      range: 0.5...10, unit: "秒")
                        settingSlider("设备轮询间隔", value: $config.devicePollInterval,
                                      range: 1...30, unit: "秒")
                    }
                    .padding(8)
                }

                // 执行设置
                GroupBox("执行设置") {
                    VStack(alignment: .leading, spacing: 12) {
                        settingSlider("默认事件延迟", value: $config.defaultEventDelay,
                                      range: 0...10, unit: "秒")
                        settingRow("重试次数", value: $config.retryCount, range: 0...10)
                        settingSlider("命令超时", value: $config.commandTimeout,
                                      range: 5...120, unit: "秒")
                    }
                    .padding(8)
                }

                // 图像识别设置
                GroupBox("图像识别设置") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("默认相似度阈值")
                                .frame(width: 140, alignment: .trailing)
                            Slider(value: Binding(
                                get: { Double(config.defaultSimilarityThreshold) },
                                set: { config.defaultSimilarityThreshold = Int($0) }
                            ), in: 50...100, step: 1)
                            Text("\(config.defaultSimilarityThreshold)%")
                                .frame(width: 40)
                        }
                    }
                    .padding(8)
                }

                // 录制设置
                GroupBox("录制设置") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("自动计算延迟")
                                .frame(width: 140, alignment: .trailing)
                            Toggle("", isOn: $config.recordingAutoDelay)
                        }
                        settingSlider("最小录制延迟", value: $config.recordingMinDelay,
                                      range: 0.1...2, unit: "秒")
                        settingSlider("最大录制延迟", value: $config.recordingMaxDelay,
                                      range: 1...30, unit: "秒")
                    }
                    .padding(8)
                }

                // 截图设置
                GroupBox("截图设置") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack(spacing: 8) {
                            Text("保存目录")
                                .frame(width: 140, alignment: .trailing)
                            Text(ScreenshotService.shared.currentDirectoryPath)
                                .font(.caption)
                                .lineLimit(1)
                                .truncationMode(.middle)
                                .textSelection(.enabled)
                            Spacer()
                            Button("选择...") { selectScreenshotDirectory() }
                            Button("打开") { openScreenshotDirectory() }
                            Button("恢复默认") {
                                config.screenshotSaveDir = "screenshots"
                                config.save()
                            }
                        }
                        Text("每次执行任务都会新建文件夹：目录/任务名_执行时间/；截图文件名以循环序号开头，例如 1_screenshot_...png。")
                            .font(.caption)
                            .foregroundColor(.secondary)
                            .padding(.leading, 148)
                    }
                    .padding(8)
                }

                // Xcode 设置
                GroupBox("Xcode 设置") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("项目路径")
                                .frame(width: 140, alignment: .trailing)
                            TextField("Xcode 项目路径", text: $config.xcodeProjectPath)
                                .textFieldStyle(.roundedBorder)
                            Button("选择...") { selectXcodeProject() }
                        }
                        HStack {
                            Text("测试 Target")
                                .frame(width: 140, alignment: .trailing)
                            TextField("测试 Target 名称", text: $config.testTargetName)
                                .textFieldStyle(.roundedBorder)
                        }
                        HStack {
                            Text("DerivedData")
                                .frame(width: 140, alignment: .trailing)
                            TextField("DerivedData 路径 (可选)", text: $config.derivedDataPath)
                                .textFieldStyle(.roundedBorder)
                            Button("选择...") { selectDerivedData() }
                        }
                    }
                    .padding(8)
                }

                // 真机签名
                GroupBox("真机签名（WDA）") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("Team ID")
                                .frame(width: 140, alignment: .trailing)
                            TextField("例如 ABCDE12345", text: $config.developerTeamID)
                                .textFieldStyle(.roundedBorder)
                        }
                        HStack {
                            Text("签名身份")
                                .frame(width: 140, alignment: .trailing)
                            TextField("Apple Development", text: $config.signingIdentity)
                                .textFieldStyle(.roundedBorder)
                        }
                        HStack {
                            Text("WDA Bundle ID")
                                .frame(width: 140, alignment: .trailing)
                            TextField("例如 com.yourname.WebDriverAgentRunner", text: $config.wdaBundleID)
                                .textFieldStyle(.roundedBorder)
                        }
                        Text("Xcode → Settings → Accounts 登录 Apple ID；Team ID 可从证书名称括号或开发者账号获取。免费账号签名 7 天有效。")
                            .font(.caption)
                            .foregroundColor(.secondary)

                        HStack(spacing: 12) {
                            Button("重签 WDA（下次会话）") { reinstallWDA() }
                            Text(wdaStatus)
                                .font(.caption)
                                .foregroundColor(.secondary)
                                .lineLimit(1)
                        }
                    }
                    .padding(8)
                }

                // 自动化连接
                GroupBox("自动化连接（iPhone）") {
                    VStack(alignment: .leading, spacing: 12) {
                        Picker("连接方式", selection: $config.automationConnectionMode) {
                            ForEach(AutomationConnectionMode.allCases, id: \.self) { mode in
                                Text(mode.displayName).tag(mode)
                            }
                        }
                        .pickerStyle(.segmented)
                        .frame(maxWidth: 480)

                        HStack {
                            Text("目标设备 UDID")
                                .frame(width: 140, alignment: .trailing)
                            TextField("必填，请填写与 WDA 地址对应的设备 UDID", text: $config.wirelessDeviceUDID)
                                .textFieldStyle(.roundedBorder)
                        }
                        HStack(spacing: 8) {
                            Text("WDA 主机")
                                .frame(width: 140, alignment: .trailing)
                            TextField("IP 或 .local 主机名，例如 iphone15.local", text: $config.wdaHost)
                                .textFieldStyle(.roundedBorder)
                            Text("端口")
                            TextField("8100", value: $config.wdaPort, format: .number)
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 76)
                        }
                        HStack(spacing: 12) {
                            Button("检测 WDA") { checkWirelessWDA() }
                            Text(wirelessCheckStatus)
                                .font(.caption)
                                .foregroundColor(.secondary)
                                .lineLimit(2)
                        }
                        .padding(.leading, 148)
                        Text("USB 模式沿用原 Appium 流程。Wi-Fi 模式会把 appium:webDriverAgentUrl 与 wdaRemotePort 传给 Appium，连接已经在 iPhone 上运行且本机可访问的 WDA；Appium 进程需由终端/lan-web 启动（或已授予“本地网络”权限）。建议优先填写 .local 主机名，IP 变化时更稳。")
                            .font(.caption)
                            .foregroundColor(.secondary)
                    }
                    .padding(8)
                }

                // 日志设置
                GroupBox("日志设置") {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("日志级别")
                                .frame(width: 140, alignment: .trailing)
                            Picker("", selection: $config.logLevel) {
                                Text("DEBUG").tag("DEBUG")
                                Text("INFO").tag("INFO")
                                Text("WARNING").tag("WARNING")
                                Text("ERROR").tag("ERROR")
                            }
                            .frame(width: 150)
                        }

                        HStack {
                            Spacer()
                            Button("清理旧日志 (>7天)") {
                                Logger.shared.clearOldLogs()
                            }
                            Button("清理旧报告 (>30天)") {
                                ReportGenerator.shared.cleanOldReports()
                            }
                        }
                    }
                    .padding(8)
                }

                // 环境检测
                GroupBox("环境检测（iOS 自动化）") {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("Developer mode / xcode-select / Appium / WDA 驱动")
                                .font(.caption)
                                .foregroundColor(.secondary)
                            Spacer()
                            Button("重新检测") {
                                environmentChecks = HostEnvironment.checks()
                            }
                        }

                        ForEach(environmentChecks) { check in
                            environmentRow(check)
                        }

                        Divider()

                        goIOSToolRow()
                        libimobiledeviceRow()
                    }
                    .padding(8)
                }

                // Appium 服务
                GroupBox("Appium 服务") {
                    HStack(spacing: 12) {
                        Circle()
                            .fill(appiumState.contains("运行中") ? .green : .gray)
                            .frame(width: 8, height: 8)
                        Text(appiumState)
                            .font(.caption)
                            .foregroundColor(.secondary)
                            .lineLimit(1)
                        Spacer()
                        Button("启动/检查") { checkAppiumService() }
                        Button("打开日志") {
                            NSWorkspace.shared.open(URL(fileURLWithPath: HostEnvironment.appiumLogPath))
                        }
                    }
                    .padding(8)
                }

                // 保存按钮
                HStack {
                    Spacer()
                    Button("恢复默认") {
                        let newConfig = AppConfig()
                        config.defaultEventDelay = newConfig.defaultEventDelay
                        config.retryCount = newConfig.retryCount
                        config.commandTimeout = newConfig.commandTimeout
                        config.defaultSimilarityThreshold = newConfig.defaultSimilarityThreshold
                    }
                    Button("保存设置") {
                        config.save()
                    }
                    .buttonStyle(.borderedProminent)
                }
            }
            .padding(20)
            .onAppear {
                environmentChecks = HostEnvironment.checks()
            }
        }
    }

    // MARK: - 辅助视图

    private func settingRow(_ label: String, value: Binding<Int>, range: ClosedRange<Int>) -> some View {
        HStack {
            Text(label)
                .frame(width: 140, alignment: .trailing)
            TextField("", value: value, format: .number)
                .textFieldStyle(.roundedBorder)
                .frame(width: 80)
            Stepper("", value: value, in: range)
                .labelsHidden()
        }
    }

    private func settingSlider(_ label: String, value: Binding<Double>, range: ClosedRange<Double>, unit: String) -> some View {
        HStack {
            Text(label)
                .frame(width: 140, alignment: .trailing)
            Slider(value: value, in: range)
            Text(String(format: "%.1f %@", value.wrappedValue, unit))
                .frame(width: 70, alignment: .trailing)
        }
    }

    private func toolCheckRow(_ name: String, path: String) -> some View {
        HStack {
            Image(systemName: ProcessRunner.shared.isToolAvailable(path) ? "checkmark.circle.fill" : "xmark.circle.fill")
                .foregroundColor(ProcessRunner.shared.isToolAvailable(path) ? .green : .red)
            Text(name)
            Spacer()
            Text(path)
                .font(.caption)
                .foregroundColor(.secondary)
        }
    }

    /// go-ios：真机隧道/截图/App 生命周期的主力工具，支持项目内置副本
    private func goIOSToolRow() -> some View {
        let available = GoIOSClient.isToolAvailable
        return HStack {
            Image(systemName: available ? "checkmark.circle.fill" : "xmark.circle.fill")
                .foregroundColor(available ? .green : .red)
            Text("go-ios (真机主力)")
            Spacer()
            Text(GoIOSClient.displayPath)
                .font(.caption)
                .foregroundColor(.secondary)
        }
    }

    /// libimobiledevice：Apple Silicon 在 /opt/homebrew，Intel 在 /usr/local
    private func libimobiledeviceRow() -> some View {
        let runner = ProcessRunner.shared
        let path = ["/opt/homebrew/bin/idevicescreenshot", "/usr/local/bin/idevicescreenshot"]
            .first { runner.isToolAvailable($0) }
        let available = path != nil
        return HStack {
            Image(systemName: available ? "checkmark.circle.fill" : "xmark.circle.fill")
                .foregroundColor(available ? .green : .red)
            Text("libimobiledevice")
            Spacer()
            Text(path ?? "未安装")
                .font(.caption)
                .foregroundColor(.secondary)
        }
    }

    private func environmentRow(_ check: HostEnvironmentCheck) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                Image(systemName: check.status.symbol)
                    .foregroundColor(environmentColor(check.status))
                Text(check.name)
                Spacer()
                Text(check.detail)
                    .font(.caption)
                    .foregroundColor(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            if let fix = check.fix {
                HStack(spacing: 6) {
                    Text(fix)
                        .font(.system(.caption, design: .monospaced))
                        .foregroundColor(.orange)
                    Button("复制") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(fix, forType: .string)
                    }
                    .buttonStyle(.borderless)
                }
                .padding(.leading, 22)
            }
        }
    }

    private func environmentColor(_ status: HostEnvironmentCheck.Status) -> Color {
        switch status {
        case .ok: return .green
        case .warning: return .orange
        case .failed: return .red
        }
    }

    private func reinstallWDA() {
        wdaStatus = "请求中..."
        Task {
            await DeviceSessionManager.shared.requestWDAReinstall()
            await MainActor.run {
                wdaStatus = "已请求：下次会话将重装 WDA（约 5–10 分钟）"
            }
        }
    }

    private func checkWirelessWDA() {
        let host = config.wdaHost.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !host.isEmpty else {
            wirelessCheckStatus = "请先填写 WDA 主机"
            return
        }
        guard let base = DeviceSessionManager.normalizeWDA(host: host, port: config.wdaPort)?.url,
              let statusURL = URL(string: base + "/status") else {
            wirelessCheckStatus = "WDA 地址无效"
            return
        }
        wirelessCheckStatus = "检测中..."
        Task {
            var request = URLRequest(url: statusURL)
            request.timeoutInterval = 8
            do {
                let (data, response) = try await URLSession.shared.data(for: request)
                guard let http = response as? HTTPURLResponse, http.statusCode < 400,
                      let json = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let value = json["value"] as? [String: Any],
                      (value["ready"] as? Bool) == true else {
                    wirelessCheckStatus = "WDA 未就绪（HTTP \((response as? HTTPURLResponse)?.statusCode ?? 0)）"
                    return
                }
                let version = (value["build"] as? [String: Any])?["version"] as? String ?? "?"
                wirelessCheckStatus = "WDA 已就绪 · 版本 \(version) · \(base)"
            } catch {
                wirelessCheckStatus = "WDA 不可达：\(error.localizedDescription)"
            }
        }
    }

    private func checkAppiumService() {
        appiumState = "启动中..."
        Task {
            do {
                let url = try await AppiumServerManager.shared.ensureRunning()
                let state = await AppiumServerManager.shared.stateDescription()
                await MainActor.run {
                    appiumState = "\(state) · \(url.absoluteString)"
                }
            } catch {
                await MainActor.run {
                    appiumState = "启动失败: \(error.localizedDescription)"
                }
            }
        }
    }

    private func selectScreenshotDirectory() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "选择截图保存目录"
        if panel.runModal() == .OK, let url = panel.url {
            config.screenshotSaveDir = url.path
            config.save()
        }
    }

    private func openScreenshotDirectory() {
        NSWorkspace.shared.open(URL(fileURLWithPath: ScreenshotService.shared.currentDirectoryPath))
    }

    private func selectXcodeProject() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = true
        panel.allowedContentTypes = [.init(filenameExtension: "xcodeproj")!]
        if panel.runModal() == .OK, let url = panel.url {
            config.xcodeProjectPath = url.path
        }
    }

    private func selectDerivedData() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        if panel.runModal() == .OK, let url = panel.url {
            config.derivedDataPath = url.path
        }
    }
}
