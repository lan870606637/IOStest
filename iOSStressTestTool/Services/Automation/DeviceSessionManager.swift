import Foundation
import Darwin

// 与 lan-web 共用创建锁。只共享候选 ID，设备身份由 Appium 实时确认。
private struct WirelessSessionLock {
    let descriptor: Int32
    let candidate: URL

    static func acquire() async throws -> Self {
        let directory = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/iOSStressTestTool")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let fd = open(directory.appendingPathComponent("session-create.lock").path, O_CREAT | O_RDWR | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw AutomationError.backendUnavailable("无法打开无线会话锁") }
        do {
            for _ in 0..<1800 {
                if flock(fd, LOCK_EX | LOCK_NB) == 0 {
                    return Self(descriptor: fd, candidate: directory.appendingPathComponent("wireless-session.id"))
                }
                guard errno == EWOULDBLOCK else { break }
                try await Task.sleep(nanoseconds: 100_000_000)
            }
            throw AutomationError.backendUnavailable("等待无线会话锁失败")
        } catch {
            close(fd)
            throw error
        }
    }
}

// MARK: - 设备会话管理
/// 一台设备复用一个 Appium 会话。会话创建代价高（真机 10–40 秒），
/// 任务执行期间必须复用，不能每条事件重建。
actor DeviceSessionManager {
    static let shared = DeviceSessionManager()

    private struct SessionRecord {
        let id: String
        let bundleId: String?
        let platformVersion: String?
        let wirelessURL: String?
    }

    private struct WirelessTarget {
        let url: String
        let port: Int
    }

    private var records: [String: SessionRecord] = [:]
    private var inFlight: [String: Task<String, Error>] = [:]
    private var client: AppiumClient?
    /// 下一次建会话时强制重装 WDA（免费证书 7 天到期后重签用）
    private var forceNewWDA = false

    // MARK: - 会话

    func ensureSession(udid: String,
                       bundleId: String?,
                       platformVersion: String?) async throws -> String {
        let desiredWireless = try wirelessTarget(for: udid)
        if let record = records[udid] {
            if let bundleId, record.bundleId != bundleId {
                // 目标 App 变了，旧会话不能复用。
                await closeSession(udid: udid)
            } else if record.wirelessURL == desiredWireless?.url {
                // 复用前先探测一次；Wi-Fi 抖动或 WDA 重启后的失效会话要自动重建。
                var alive = false
                if let client = try? await activeClient() {
                    alive = await client.isSessionAlive(record.id)
                }
                if alive {
                    return record.id
                }
                Logger.shared.warning("已有 Appium 会话失效，准备重建: \(record.id)")
                await closeSession(udid: udid)
            } else {
                // 连接方式或 WDA 地址变了，按新配置重建。
                await closeSession(udid: udid)
            }
        }

        if let existing = inFlight[udid] {
            return try await existing.value
        }

        let task = Task<String, Error> {
            try await self.createSession(udid: udid,
                                         bundleId: bundleId,
                                         platformVersion: platformVersion)
        }
        inFlight[udid] = task

        do {
            let sessionId = try await task.value
            records[udid] = SessionRecord(id: sessionId,
                                          bundleId: bundleId,
                                          platformVersion: platformVersion,
                                          wirelessURL: desiredWireless?.url)
            inFlight[udid] = nil
            return sessionId
        } catch {
            inFlight[udid] = nil
            throw error
        }
    }

    /// USB 模式返回 nil（保持原行为）；Wi-Fi 模式要求目标 UDID 一致并使用运行中的 WDA。
    private func wirelessTarget(for udid: String) throws -> WirelessTarget? {
        let config = AppConfig.shared
        guard config.automationConnectionMode == .wifi else { return nil }
        let target = config.wirelessDeviceUDID.trimmingCharacters(in: .whitespacesAndNewlines)
        if target.isEmpty || target.lowercased() != udid.lowercased() {
            throw AutomationError.backendUnavailable(
                "当前设备 UDID \(udid) 与设置的无线目标 UDID \(target) 不一致，已拒绝以避免串设备"
            )
        }
        guard let normalized = Self.normalizeWDA(host: config.wdaHost, port: config.wdaPort) else {
            throw AutomationError.backendUnavailable(
                "Wi-Fi 模式需要在设置中填写有效的 WDA 主机（IP 或 .local 主机名）和端口"
            )
        }
        return WirelessTarget(url: normalized.url, port: normalized.port)
    }

    static func normalizeWDA(host: String, port: Int) -> (url: String, port: Int)? {
        let raw = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return nil }
        var components = URLComponents()
        if raw.contains("://") {
            guard let parsed = URLComponents(string: raw),
                  let parsedHost = parsed.host, !parsedHost.isEmpty else { return nil }
            components = parsed
            components.port = parsed.port ?? port
        } else if raw.filter({ $0 == ":" }).count == 1,
                  let colon = raw.lastIndex(of: ":"),
                  let embeddedPort = Int(raw[raw.index(after: colon)...]),
                  (1...65535).contains(embeddedPort) {
            let plainHost = String(raw[..<colon]).trimmingCharacters(in: .whitespaces)
            guard !plainHost.isEmpty else { return nil }
            components.scheme = "http"
            components.host = plainHost
            components.port = embeddedPort
        } else {
            components.scheme = "http"
            components.host = raw
            components.port = port
        }
        guard let hostValue = components.host, !hostValue.isEmpty,
              let finalPort = components.port, (1...65535).contains(finalPort) else { return nil }
        components.scheme = (components.scheme == "https") ? "https" : "http"
        components.path = ""
        components.queryItems = nil
        components.fragment = nil
        guard var value = components.url?.absoluteString else { return nil }
        while value.hasSuffix("/") { value.removeLast() }
        return (value, finalPort)
    }

    private func resolvedPlatformVersion(udid: String, provided: String?) async -> String? {
        var version = (provided ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if version.lowercased().hasPrefix("ios ") { version = String(version.dropFirst(4)) }
        if !version.isEmpty { return version }
        let fromDevices: String? = await MainActor.run {
            DeviceService.shared.devices.first(where: { $0.udid == udid })?.osVersion
        }
        if let fromDevices {
            var value = fromDevices.trimmingCharacters(in: .whitespacesAndNewlines)
            if value.lowercased().hasPrefix("ios ") { value = String(value.dropFirst(4)) }
            if !value.isEmpty { return value }
        }
        return nil
    }

    private func createSession(udid: String,
                               bundleId: String?,
                               platformVersion: String?) async throws -> String {
        let wireless = try wirelessTarget(for: udid)
        let lock = wireless == nil ? nil : try await WirelessSessionLock.acquire()
        defer { if let lock { close(lock.descriptor) } }
        let client = try await activeClient()
        if let wireless, let lock,
           let id = try? String(contentsOf: lock.candidate, encoding: .utf8).trimmingCharacters(in: .whitespacesAndNewlines),
           await client.matchesWirelessSession(id, udid: udid, wda: wireless.url) {
            if let bundleId, !bundleId.isEmpty {
                _ = try await client.execute(sessionId: id, script: "mobile: activateApp", args: [["bundleId": bundleId]])
            }
            Logger.shared.info("复用共享 Wi-Fi Appium 会话: \(id)")
            return id
        }

        var capabilities: [String: Any] = [
            "platformName": "iOS",
            "appium:automationName": "XCUITest",
            "appium:udid": udid,
            "appium:noReset": true,
            "appium:newCommandTimeout": 600,
            "appium:wdaLaunchTimeout": 300_000,
            "appium:wdaConnectionTimeout": 300_000,
        ]
        if let bundleId, !bundleId.isEmpty {
            capabilities["appium:bundleId"] = bundleId
        }

        if let wireless {
            // WDA 离线时尽快让出创建锁，由 lan-web 负责拉起测试进程。
            guard let statusURL = URL(string: wireless.url + "/status") else {
                throw AutomationError.backendUnavailable("WDA 地址无效")
            }
            let request = URLRequest(url: statusURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8)
            let (data, _) = try await URLSession.shared.data(for: request)
            guard let json = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let value = json["value"] as? [String: Any], value["ready"] as? Bool == true else {
                throw AutomationError.backendUnavailable("WDA 尚未就绪，请启动 lan-web 或手动启动 WDA")
            }
            // 连接已经在运行的 WDA：不传 derivedDataPath / 签名参数，避免触发 Xcode 重建。
            guard let version = await resolvedPlatformVersion(udid: udid, provided: platformVersion) else {
                throw AutomationError.backendUnavailable(
                    "Wi-Fi 模式需要目标设备的 iOS 版本；请先刷新设备列表，或切回 USB 建立一次会话"
                )
            }
            capabilities["appium:platformVersion"] = version
            capabilities["appium:webDriverAgentUrl"] = wireless.url
            capabilities["appium:wdaRemotePort"] = wireless.port
            if forceNewWDA {
                forceNewWDA = false
                Logger.shared.warning("Wi-Fi 模式不会重装 WDA；如需重签请先切到 USB 模式建立一次会话")
            }
            Logger.shared.info("创建 Wi-Fi Appium 会话: udid=\(udid), wda=\(wireless.url), bundleId=\(bundleId ?? "-")")
        } else {
            capabilities["appium:derivedDataPath"] = HostEnvironment.derivedDataPath
            if let version = await resolvedPlatformVersion(udid: udid, provided: platformVersion) {
                capabilities["appium:platformVersion"] = version
            }
            for (key, value) in Self.signingCapabilities() {
                capabilities[key] = value
            }
            if forceNewWDA {
                // 让 Appium 卸载旧 WDA，用当前证书重新签名安装
                capabilities["appium:useNewWDA"] = true
                forceNewWDA = false
            }
            Logger.shared.info("创建 USB Appium 会话: udid=\(udid), bundleId=\(bundleId ?? "-")")
        }

        let id = try await client.createSession(capabilities)
        if let lock {
            do { try id.write(to: lock.candidate, atomically: true, encoding: .utf8) }
            catch { Logger.shared.warning("保存共享会话失败: \(error)") }
        }
        return id
    }

    /// 真机签名参数：完全由设置页提供，留空则不传（模拟器场景）。
    private static func signingCapabilities() -> [String: Any] {
        let config = AppConfig.shared
        let team = config.developerTeamID.trimmingCharacters(in: .whitespacesAndNewlines)
        let identity = config.signingIdentity.trimmingCharacters(in: .whitespacesAndNewlines)
        let bundle = config.wdaBundleID.trimmingCharacters(in: .whitespacesAndNewlines)

        var capabilities: [String: Any] = [:]
        if !team.isEmpty {
            capabilities["appium:xcodeOrgId"] = team
            capabilities["appium:allowProvisioningDeviceRegistration"] = true
        }
        if !identity.isEmpty {
            capabilities["appium:xcodeSigningId"] = identity
        }
        if !bundle.isEmpty {
            capabilities["appium:updatedWDABundleId"] = bundle
        }
        return capabilities
    }

    func sessionId(for udid: String) -> String? {
        records[udid]?.id
    }

    func invalidate(udid: String) {
        records.removeValue(forKey: udid)
    }

    func closeSession(udid: String) async {
        guard let record = records.removeValue(forKey: udid) else { return }
        if record.wirelessURL == nil, let client {
            await client.deleteSession(record.id)
        }
    }

    func closeAll() async {
        let snapshot = records
        records.removeAll()
        inFlight.removeAll()
        guard let client else { return }
        for (_, record) in snapshot where record.wirelessURL == nil {
            await client.deleteSession(record.id)
        }
    }

    /// 免费证书到期后调用：关闭现有会话，下一次建会话强制重装 WDA。
    func requestWDAReinstall() async {
        forceNewWDA = true
        await closeAll()
        Logger.shared.info("已请求重装 WDA：下一次会话将重新签名安装")
    }

    func shutdown() async {
        await closeAll()
        await AppiumServerManager.shared.stop()
    }

    // MARK: - 客户端

    /// 供 Backend 直接发命令；同时确保 Appium 服务已启动。
    func activeClient() async throws -> AppiumClient {
        let url = try await AppiumServerManager.shared.ensureRunning()
        if let client, client.baseURL == url {
            return client
        }
        let newClient = AppiumClient(baseURL: url)
        client = newClient
        return newClient
    }

    func activeSessionCount() -> Int {
        records.count
    }

    func activeSessions() -> [String: String] {
        records.mapValues { $0.id }
    }
}
