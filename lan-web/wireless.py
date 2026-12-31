#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Wi-Fi / WDA helpers for the IOStest LAN Web console.

The module deliberately has no third-party dependencies so it also works with
the Python shipped inside Xcode.  It handles three concerns:

* loading the target iPhone / WDA configuration;
* reading CoreDevice (``xcrun devicectl``) and probing WebDriverAgent over LAN;
* starting Appium and a prebuilt WebDriverAgent when they are not running yet.
"""

import glob
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
APP_SUPPORT = Path.home() / "Library/Application Support/iOSStressTestTool"
RUNTIME = APP_SUPPORT / "runtime"
APP_CONFIG_PATH = APP_SUPPORT / "config.json"
DEFAULT_APPIUM_URL = "http://127.0.0.1:4723"
DEFAULT_WDA_PORT = 8100
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_json(path):
    try:
        with open(str(path), "r", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _first(*values):
    for value in values:
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return value
    return None


def _as_bool(value, default=True):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
    return default


def _as_port(value, default=DEFAULT_WDA_PORT):
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def split_host_port(value, port):
    """Return ``(host, port)`` from an IP, hostname, host:port or http URL."""
    raw = str(value or "").strip()
    embedded = None
    if "://" in raw:
        parsed = urlparse(raw)
        raw = parsed.hostname or ""
        embedded = parsed.port
    elif raw.count(":") == 1 and raw.rsplit(":", 1)[1].strip().isdigit():
        raw, tail = raw.rsplit(":", 1)
        embedded = _as_port(tail, None)
    raw = raw.strip().strip("/")
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    return raw, embedded or _as_port(port)


def wda_base_url(host, port=DEFAULT_WDA_PORT):
    host, port = split_host_port(host, port)
    if not host:
        return ""
    shown = "[%s]" % host if ":" in host else host
    return "http://%s:%d" % (shown, port)


def build_wireless_capabilities(config, udid, platform_version, wda_url):
    """Capabilities for connecting Appium to an already running Wi-Fi WDA."""
    capabilities = {
        "platformName": "iOS",
        "appium:automationName": "XCUITest",
        "appium:udid": udid,
        "appium:webDriverAgentUrl": wda_url,
        "appium:wdaRemotePort": int(config.wda_port),
        "appium:noReset": True,
        "appium:newCommandTimeout": 600,
        "appium:wdaLaunchTimeout": 300000,
        "appium:wdaConnectionTimeout": 300000,
    }
    version = platform_version or config.platform_version
    if version:
        capabilities["appium:platformVersion"] = str(version)
    return capabilities


def session_matches_target(capabilities, target_udid):
    if not target_udid:
        return True
    if not isinstance(capabilities, dict):
        return False
    found = (
        capabilities.get("udid")
        or capabilities.get("appium:udid")
        or capabilities.get("deviceUDID")
        or ""
    )
    return str(found).lower() == str(target_udid).lower()


def classify_connection(capabilities, device_record=None):
    """Classify the active automation transport as usb / wifi / unknown."""
    capabilities = capabilities if isinstance(capabilities, dict) else {}
    if capabilities.get("webDriverAgentUrl") or capabilities.get("appium:webDriverAgentUrl"):
        return "wifi"
    transport = (device_record or {}).get("transportType") or ""
    if transport == "localNetwork":
        return "wifi"
    if transport == "wired":
        return "usb"
    return "unknown"


class AutomationConfig:
    """Target-device configuration for lan-web (env > ios_config.json > Mac App)."""

    def __init__(self):
        self.installed_runner = ""
        self.pairing_bypass = None
        self.mode = "auto"
        self.udid = ""
        self.wda_host = ""
        self.wda_port = DEFAULT_WDA_PORT
        self.platform_version = ""
        self.auto_start_wda = True
        self.auto_start_appium = True
        self.launch_timeout = 180
        self.appium_url = DEFAULT_APPIUM_URL
        self.appium_log = ""
        self.auto_appium_log = str(ROOT / ".appium.log")
        self.xctestrun = ""
        self.wda_project = ""
        self.derived_data = ""
        self.team_id = ""
        self.bundle_id = ""
        self.signing_identity = "Apple Development"
        self.web_config_path = ""
        self.app_config_path = ""
        self.errors = []

    @classmethod
    def load(cls, env=None, root=None):
        env = os.environ if env is None else env
        root = Path(root) if root else ROOT
        config = cls()
        web_path = Path(env.get("IOS_CONFIG") or (root / "ios_config.json"))
        app_path = Path(env.get("IOS_APP_CONFIG") or APP_CONFIG_PATH)
        web = _read_json(web_path)
        app = _read_json(app_path)
        config.web_config_path = str(web_path)
        config.app_config_path = str(app_path)

        mode = str(_first(env.get("IOS_CONNECTION_MODE"), web.get("connectionMode"),
                          app.get("automationConnectionMode"), "auto")).strip().lower()
        if mode not in ("auto", "usb", "wifi"):
            config.errors.append("未知连接模式 %r，已回退为 auto" % mode)
            mode = "auto"
        config.mode = mode
        if mode != "usb" and not env.get("IOS_UDID"):
            config.pairing_bypass = web.get("pairingProxyBypass")
        config.udid = str(_first(env.get("IOS_UDID"), web.get("udid"), web.get("deviceUDID"),
                                 app.get("wirelessDeviceUDID"), "") or "").strip()

        runner = str(web.get("installedWdaRunner", "")).strip()
        if runner and config.udid and config.udid == web.get("udid"):
            if re.fullmatch(r"[A-Za-z0-9-]+(?:[.][A-Za-z0-9-]+)+[.]xctrunner", runner):
                config.installed_runner = runner
            else:
                config.errors.append("忽略无效的 installedWdaRunner")

        host_source = str(_first(env.get("IOS_WDA_URL"), env.get("IOS_WDA_HOST"),
                                 web.get("wdaUrl"), web.get("wdaHost"), app.get("wdaHost"), "") or "").strip()
        configured_port = _first(env.get("IOS_WDA_PORT"), web.get("wdaPort"), app.get("wdaPort"))
        host, embedded_port = split_host_port(host_source, configured_port or DEFAULT_WDA_PORT)
        config.wda_host = host
        config.wda_port = _as_port(configured_port, embedded_port)

        config.platform_version = str(_first(env.get("IOS_PLATFORM_VERSION"),
                                             web.get("platformVersion"), "") or "").strip()
        config.auto_start_wda = _as_bool(_first(env.get("WDA_AUTO_START"), web.get("autoStartWDA")), True)
        config.auto_start_appium = _as_bool(_first(env.get("APPIUM_AUTO_START"), web.get("autoStartAppium")), True)
        try:
            config.launch_timeout = max(30, int(_first(env.get("WDA_LAUNCH_TIMEOUT"),
                                                       web.get("wdaLaunchTimeout"), 180)))
        except (TypeError, ValueError):
            config.launch_timeout = 180
        config.appium_url = str(_first(env.get("APPIUM_URL"), web.get("appiumUrl"),
                                       DEFAULT_APPIUM_URL)).rstrip("/")
        config.appium_log = str(_first(env.get("APPIUM_LOG"), web.get("appiumLog"), ""))
        config.auto_appium_log = str(_first(web.get("autoAppiumLog"), root / ".appium.log"))
        config.xctestrun = str(_first(env.get("WDA_XCTESTRUN"), web.get("xctestrun"), ""))
        config.wda_project = str(_first(env.get("WDA_PROJECT"), web.get("wdaProject"), ""))
        config.derived_data = str(_first(env.get("WDA_DERIVED_DATA"), web.get("derivedDataPath"), ""))
        config.team_id = str(_first(env.get("XCODE_DEVELOPMENT_TEAM"), web.get("developerTeamID"),
                                    app.get("developerTeamID"), "")).strip()
        config.bundle_id = str(_first(env.get("WDA_BUNDLE_ID"), web.get("wdaBundleID"),
                                      app.get("wdaBundleID"), "")).strip()
        config.signing_identity = str(_first(env.get("WDA_SIGNING_IDENTITY"), web.get("signingIdentity"),
                                             app.get("signingIdentity"), "Apple Development")).strip()
        return config

    @property
    def wireless_enabled(self):
        return self.mode in ("auto", "wifi")

    @property
    def can_create_wireless(self):
        return self.wireless_enabled and bool(self.udid)

    def candidate_hostnames(self, record=None):
        hosts = []
        if self.wda_host:
            hosts.append(self.wda_host)
        record = record or {}
        for key in ("localHostnames", "potentialHostnames"):
            for host in record.get(key) or []:
                hosts.append(str(host))
        name = str(record.get("name") or "").strip().lower()
        slug = re.sub(r"[^a-z0-9.-]+", "-", name).strip("-")
        if slug:
            hosts.append(slug + ".local")
        result, seen = [], set()
        for host in hosts:
            clean = str(host or "").strip().strip("/").lower()
            if clean and clean not in seen:
                seen.add(clean)
                result.append(clean)
        return result

    def candidate_wda_urls(self, record=None):
        urls, seen = [], set()
        for host in self.candidate_hostnames(record):
            url = wda_base_url(host, self.wda_port)
            if url and url not in seen:
                seen.add(url)
                urls.append(url)
        return urls

    def describe(self):
        return {
            "mode": self.mode,
            "targetUdid": self.udid,
            "wdaHost": self.wda_host,
            "wdaPort": self.wda_port,
            "wdaUrl": wda_base_url(self.wda_host, self.wda_port) if self.wda_host else "",
            "autoStartWDA": self.auto_start_wda,
            "autoStartAppium": self.auto_start_appium,
            "appiumUrl": self.appium_url,
            "platformVersion": self.platform_version,
            "configPath": self.web_config_path,
            "errors": list(self.errors),
        }


def normalize_device_record(record):
    """Convert old or new devicectl JSON entries to a small stable dictionary."""
    if not isinstance(record, dict):
        return None
    properties = record.get("properties") or {}
    hardware = record.get("hardwareProperties") or properties.get("hardware") or {}
    device = record.get("deviceProperties") or {}
    state_props = properties.get("state") or {}
    software = properties.get("software") or {}
    connection = record.get("connectionProperties") or properties.get("connection") or {}

    fidelity = hardware.get("reality") or hardware.get("fidelity") or device.get("deviceFidelity") or ""
    if fidelity and fidelity != "physical":
        return None
    udid = hardware.get("udid") or device.get("udid") or ""
    if not udid:
        return None

    def software_version(key):
        value = device.get(key) or software.get(key)
        if isinstance(value, dict):
            value = value.get("stringValue") or value.get("name")
        return str(value or "").strip()

    os_version = software_version("osVersionNumber")
    if os_version.lower().startswith("ios "):
        os_version = os_version[4:].strip()
    hostnames = []
    for key in ("localHostnames", "potentialHostnames"):
        hostnames.extend(str(v) for v in (connection.get(key) or []))
    return {
        "udid": str(udid),
        "coreDeviceID": str(record.get("identifier") or ""),
        "name": str(device.get("name") or state_props.get("name") or hardware.get("marketingName") or "Unknown"),
        "model": str(hardware.get("marketingName") or hardware.get("productType") or ""),
        "productType": str(hardware.get("productType") or ""),
        "osVersion": os_version or "Unknown",
        "transportType": str(connection.get("transportType") or ""),
        "tunnelIPAddress": str(connection.get("tunnelIPAddress") or ""),
        "tunnelState": str(connection.get("tunnelState") or connection.get("state") or ""),
        "pairingState": str(connection.get("pairingState") or ""),
        "localHostnames": hostnames,
        "potentialHostnames": [h for h in hostnames if h.endswith(".local")],
        "fidelity": fidelity or "physical",
    }


def list_device_records(timeout=20):
    try:
        result = subprocess.run(
            ["/usr/bin/xcrun", "devicectl", "list", "devices", "--json-output", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            check=False, text=True,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("devicectl 执行失败：%s" % exc)
    if not result.stdout.strip():
        detail = (result.stderr or "").strip().splitlines()
        raise RuntimeError("devicectl 没有返回 JSON：%s" % (detail[-1] if detail else "未知错误"))
    try:
        payload = json.loads(result.stdout)
        records = payload["result"]["devices"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("devicectl JSON 解析失败：%s" % exc)
    devices = []
    for record in records:
        normalized = normalize_device_record(record)
        if normalized:
            devices.append(normalized)
    return devices


def find_device_record(udid, records=None):
    records = list_device_records() if records is None else records
    target = str(udid or "").lower()
    for record in records:
        if target and str(record.get("udid") or "").lower() == target:
            return record
    return None


def http_json(url, method="GET", body=None, timeout=3.0):
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json; charset=utf-8")
    with OPENER.open(request, timeout=timeout) as response:
        raw = response.read()
        try:
            return response.status, json.loads(raw.decode("utf-8"))
        except ValueError:
            return response.status, {"value": raw.decode("utf-8", "replace")}


def wda_status(base_url, timeout=2.0):
    base = str(base_url or "").rstrip("/")
    started = time.time()
    result = {
        "url": base, "reachable": False, "ready": False, "state": "",
        "message": "", "version": "", "osVersion": "", "iosIP": "",
        "error": None, "checkedAt": None,
    }
    if not base:
        result["error"] = "未配置 WDA 地址"
        return result
    try:
        status, payload = http_json(base + "/status", timeout=timeout)
    except urllib.error.HTTPError as exc:
        result["reachable"] = True
        result["error"] = "HTTP %s" % exc.code
    except Exception as exc:
        result["error"] = str(getattr(exc, "reason", None) or exc)
    else:
        result["reachable"] = True
        value = payload.get("value") if isinstance(payload, dict) else None
        if isinstance(value, dict):
            result["ready"] = bool(value.get("ready")) and status < 400
            result["state"] = str(value.get("state") or "")
            result["message"] = str(value.get("message") or "")
            result["version"] = str((value.get("build") or {}).get("version") or "")
            result["osVersion"] = str((value.get("os") or {}).get("version") or "")
            result["iosIP"] = str((value.get("ios") or {}).get("ip") or "")
            if not result["ready"]:
                result["error"] = result["message"] or "WDA 尚未 ready"
        else:
            result["error"] = "WDA /status 返回格式异常"
    result["checkedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    result["latencyMs"] = int((time.time() - started) * 1000)
    return result


def probe_url(url, record):
    """Avoid slow mDNS lookups only for the paired target's own CoreDevice names."""
    record = record or {}
    endpoint = urlparse(url)
    host = endpoint.hostname or ""
    if (endpoint.scheme == "http" and host.endswith(".coredevice.local")
            and record.get("pairingState") == "paired" and record.get("tunnelState") == "connected"
            and record.get("tunnelIPAddress")
            and host in {h.lower() for h in record.get("localHostnames", [])}):
        return wda_base_url(record["tunnelIPAddress"], endpoint.port or DEFAULT_WDA_PORT)
    return url


def find_ready_wda(urls, timeout=1.5, total_timeout=5.0, record=None):
    """Probe candidate URLs and return ``(ready_url, first_status, all_statuses)``."""
    started = time.time()
    statuses, first = [], None
    for url in urls:
        remaining = total_timeout - (time.time() - started)
        if remaining <= 0.1:
            break
        status = wda_status(probe_url(url, record), timeout=min(timeout, remaining))
        status["url"] = url
        statuses.append(status)
        if first is None:
            first = status
        if status.get("ready"):
            return url, status, statuses
    return None, first, statuses


def appium_is_ready(appium_url, timeout=1.5):
    try:
        status, payload = http_json(str(appium_url).rstrip("/") + "/status", timeout=timeout)
    except Exception:
        return False
    value = payload.get("value") if isinstance(payload, dict) else None
    return status < 400 and isinstance(value, dict) and bool(value.get("ready"))


def _executable(path):
    return bool(path) and os.path.isfile(str(path)) and os.access(str(path), os.X_OK)


def find_node():
    candidates = []
    if os.environ.get("NODE_BINARY"):
        candidates.append(os.environ["NODE_BINARY"])
    candidates.extend([shutil.which("node"), "/opt/homebrew/bin/node", "/usr/local/bin/node"])
    home = str(Path.home())
    for pattern in (
        home + "/.workbuddy/binaries/node/versions/*/bin/node",
        home + "/.nvm/versions/node/*/bin/node",
        home + "/.fnm/node-versions/*/installation/bin/node",
    ):
        candidates.extend(sorted(glob.glob(pattern), reverse=True))
    candidates.append(home + "/.volta/bin/node")
    for candidate in candidates:
        if _executable(candidate):
            return candidate
    try:
        result = subprocess.run(["/bin/zsh", "-lc", "command -v node"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=5, text=True, check=False)
        if result.returncode == 0 and _executable(result.stdout.strip()):
            return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def appium_home_candidates():
    candidates = []
    if os.environ.get("APPIUM_HOME"):
        candidates.append(os.environ["APPIUM_HOME"])
    candidates.extend([
        str(ROOT.parent / ".tools" / "appium-home"),
        str(RUNTIME / "appium-home"),
        str(RUNTIME / "appium"),
    ])
    return candidates


def find_appium_home():
    for path in appium_home_candidates():
        if os.path.isdir(os.path.join(path, "node_modules", "appium-xcuitest-driver")):
            return path
    for path in appium_home_candidates():
        if os.path.isdir(path):
            return path
    return None


def find_appium_entry():
    candidates = []
    if os.environ.get("APPIUM_BINARY"):
        candidates.append(os.environ["APPIUM_BINARY"])
    candidates.extend([
        str(RUNTIME / "appium" / "node_modules" / "appium" / "index.js"),
        str(RUNTIME / "appium" / "node_modules".replace("node_modules", ".bin") / "appium"),
        str(ROOT.parent / ".tools" / "appium" / "node_modules" / "appium" / "index.js"),
        "/opt/homebrew/lib/node_modules/appium/index.js",
        "/usr/local/lib/node_modules/appium/index.js",
    ])
    for candidate in candidates:
        if os.path.isfile(candidate):
            return os.path.realpath(candidate)
    return None


def _tail(path, lines=30):
    try:
        with open(str(path), "r", encoding="utf-8", errors="replace") as handle:
            return "\n".join(handle.read().splitlines()[-lines:])
    except OSError:
        return ""


def _stop_local_appium(port, log_fn=None):
    """Stop a verified local Appium listener before replacing it with a terminal-owned one."""
    try:
        result = subprocess.run(["/usr/sbin/lsof", "-nP", "-tiTCP:%d" % int(port), "-sTCP:LISTEN"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, text=True, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    pids = [int(line.strip()) for line in result.stdout.splitlines() if line.strip().isdigit()]
    killed = False
    for pid in pids:
        try:
            command = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     timeout=5, text=True, check=False).stdout
        except (OSError, subprocess.TimeoutExpired) as exc:
            if log_fn:
                log_fn("无法确认端口 %s 的进程身份，未自动重启 Appium：%s" % (port, exc))
            return False
        if "appium" not in command.lower():
            if log_fn:
                log_fn("端口 %s 不是 Appium 进程，拒绝终止：%s" % (port, command.strip()[:120]))
            return False
        try:
            os.kill(pid, signal.SIGTERM)
            killed = True
        except OSError:
            continue
    deadline = time.time() + 6
    while killed and time.time() < deadline:
        still = subprocess.run(["/usr/sbin/lsof", "-nP", "-tiTCP:%d" % int(port), "-sTCP:LISTEN"],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=3, text=True, check=False).stdout
        if not still.strip():
            break
        time.sleep(0.3)
    if killed and log_fn:
        log_fn("已停止旧的本地 Appium 监听进程（端口 %s）" % port)
    return killed


def ensure_appium_running(config, log_fn=None, timeout=30, restart_existing=False):
    """Make sure Appium is usable, starting a terminal-owned instance if needed."""
    if appium_is_ready(config.appium_url):
        if not restart_existing:
            return False, "复用已运行的 Appium"
    parsed = urlparse(config.appium_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 4723
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError("Appium 不可用且不是本机地址，无法自动启动：%s" % config.appium_url)
    if not config.auto_start_appium:
        raise RuntimeError("Appium 未运行，且配置已关闭自动启动")
    if restart_existing and appium_is_ready(config.appium_url):
        _stop_local_appium(port, log_fn)
        for _ in range(20):
            if not appium_is_ready(config.appium_url, timeout=0.5):
                break
            time.sleep(0.25)
    node = find_node()
    entry = find_appium_entry()
    home = find_appium_home()
    if not node or not entry:
        raise RuntimeError("未找到 Node.js 或 Appium；请设置 NODE_BINARY / APPIUM_BINARY")
    log_path = Path(config.auto_appium_log)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    boot_log_path = Path(str(log_path) + ".boot")
    env = dict(os.environ)
    env["PATH"] = os.path.dirname(node) + ":/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    if home:
        env["APPIUM_HOME"] = home
    if os.path.isdir("/Applications/Xcode.app/Contents/Developer"):
        env["DEVELOPER_DIR"] = "/Applications/Xcode.app/Contents/Developer"
    command = [node, entry, "--address", host, "--port", str(port),
               "--log", str(log_path), "--log-level", "info"]
    with open(str(boot_log_path), "ab") as handle:
        process = subprocess.Popen(command, stdout=handle, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, env=env, start_new_session=True)
    if log_fn:
        log_fn("已在后台启动 Appium（端口 %s，PID %s，日志 %s）" % (port, process.pid, log_path))
    deadline = time.time() + max(5, timeout)
    while time.time() < deadline:
        if process.poll() is not None:
            tail = _tail(boot_log_path, 12) or _tail(log_path, 12)
            raise RuntimeError("Appium 启动后退出（code %s）：%s" % (process.returncode, tail))
        if appium_is_ready(config.appium_url):
            return True, "已启动 Appium（端口 %s）" % port
        time.sleep(0.5)
    raise RuntimeError("等待 Appium 启动超时（端口 %s），日志：%s" % (port, _tail(boot_log_path, 12)))


class WDALauncher:
    """Starts WebDriverAgent via xcodebuild and waits for its LAN /status."""

    def __init__(self, config, log_fn=None):
        self.config = config
        self.log = log_fn or (lambda _msg: None)
        self.lock = threading.Lock()
        self.process = None
        self.started_at = 0.0
        self.last_error = None
        self.last_launch_failure = 0.0
        self.log_path = ROOT / ".wda.log"

    def _runtime_paths(self):
        xctestrun = self.config.xctestrun
        if xctestrun and os.path.isfile(xctestrun):
            return xctestrun
        pattern = str(RUNTIME / "WDA-DerivedData" / "Build" / "Products" / "WebDriverAgentRunner_iphoneos*.xctestrun")
        matches = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
        return matches[0] if matches else ""

    def _project_path(self):
        candidates = []
        if self.config.wda_project:
            candidates.append(self.config.wda_project)
        for home in appium_home_candidates():
            candidates.append(os.path.join(home, "node_modules", "appium-xcuitest-driver", "node_modules",
                                           "appium-webdriveragent", "WebDriverAgent.xcodeproj"))
        for path in candidates:
            if os.path.isdir(path):
                return path
        return ""

    def _xctestrun_for_port(self):
        source = self._runtime_paths()
        if not source:
            return ""
        port = int(self.config.wda_port)
        if port == DEFAULT_WDA_PORT:
            return source
        target = ROOT / (".wda-%d.xctestrun" % port)
        try:
            with open(source, "rb") as handle:
                payload = plistlib.load(handle)

            def override(node):
                if isinstance(node, dict):
                    env = node.get("EnvironmentVariables")
                    if isinstance(env, dict) and "USE_PORT" in env:
                        env["USE_PORT"] = str(port)
                    for value in node.values():
                        override(value)
                elif isinstance(node, list):
                    for value in node:
                        override(value)

            override(payload)
            with open(str(target), "wb") as handle:
                plistlib.dump(payload, handle)
            return str(target)
        except Exception as exc:
            self.log("生成自定义端口 xctestrun 失败：%s" % exc)
            return ""

    def _command(self, udid):
        env = dict(os.environ)
        if os.path.isdir("/Applications/Xcode.app/Contents/Developer"):
            env["DEVELOPER_DIR"] = "/Applications/Xcode.app/Contents/Developer"
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + env.get("PATH", "")
        xctestrun = self._xctestrun_for_port()
        if xctestrun:
            return ["/usr/bin/xcodebuild", "test-without-building", "-xctestrun", xctestrun,
                    "-destination", "id=%s" % udid], env
        project = self._project_path()
        if not project:
            raise RuntimeError("未找到可用的 WDA .xctestrun 或 WebDriverAgent.xcodeproj，请先在 Mac App 中建立一次会话")
        derived = self.config.derived_data or str(RUNTIME / "WDA-DerivedData")
        command = ["/usr/bin/xcodebuild", "build-for-testing", "test-without-building",
                   "-allowProvisioningUpdates", "-allowProvisioningDeviceRegistration",
                   "-project", project, "-scheme", "WebDriverAgentRunner",
                   "-derivedDataPath", derived, "-destination", "id=%s" % udid,
                   "GCC_TREAT_WARNINGS_AS_ERRORS=0", "COMPILER_INDEX_STORE_ENABLE=NO"]
        if self.config.platform_version:
            command.append("IPHONEOS_DEPLOYMENT_TARGET=%s" % self.config.platform_version)
        if self.config.team_id:
            command.append("DEVELOPMENT_TEAM=%s" % self.config.team_id)
        if self.config.signing_identity:
            command.append("CODE_SIGN_IDENTITY=%s" % self.config.signing_identity)
        if self.config.bundle_id:
            command.append("PRODUCT_BUNDLE_IDENTIFIER=%s" % self.config.bundle_id)
        command.append("APPIUM_XCODEBUILD_WDA_MARKER=1")
        env["USE_PORT"] = str(self.config.wda_port)
        return command, env

    def _launch_installed(self, udid, record):
        """Launch the signed runner without maintaining an IDE test session."""
        cfg = self.config
        url = wda_base_url(cfg.wda_host, cfg.wda_port)
        if (not cfg.installed_runner or udid != cfg.udid or not record
                or record.get("udid") != udid or probe_url(url, record) == url):
            return None
        env = {"USE_PORT": str(cfg.wda_port),
               "WDA_PRODUCT_BUNDLE_IDENTIFIER": cfg.installed_runner}
        command = ["/usr/bin/xcrun", "devicectl", "device", "process", "launch",
                   "--device", udid, "--timeout", "15",
                   "--environment-variables", json.dumps(env), cfg.installed_runner]
        try:
            subprocess.run(command, timeout=20, check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            self.log("已安装的 WDA 启动失败，回退到 xcodebuild：%s" % type(exc).__name__)
            return None
        deadline = time.monotonic() + 15
        refresh = time.monotonic() + 4
        while time.monotonic() < deadline:
            if time.monotonic() >= refresh:
                try:
                    record = find_device_record(udid)
                except RuntimeError:
                    record = None
                refresh = time.monotonic() + 4
            endpoint = probe_url(url, record)
            if endpoint == url:
                time.sleep(0.5)
                continue
            status = wda_status(endpoint, timeout=1)
            if status.get("ready"):
                self.log("已通过 devicectl 启动 WDA，配对隧道验证成功")
                self.last_error = None
                return url, dict(status, url=url)
            time.sleep(0.5)
        self.log("已安装的 WDA 未就绪，回退到 xcodebuild")
        return None

    def ensure_started(self, udid, candidates_fn, record=None):
        """Return a ready WDA URL, launching WDA once if none is reachable."""
        with self.lock:
            if not self.config.auto_start_wda:
                return None, None
            now = time.time()
            if now - self.last_launch_failure < 15 and (self.process is None or self.process.poll() is not None):
                return None, self.last_error
            if self.process is not None and self.process.poll() is None and now - self.started_at > self.config.launch_timeout:
                self._stop(self.process)
                self.process = None
            if self.process is not None and self.process.poll() is None:
                deadline = min(self.started_at + self.config.launch_timeout, now + self.config.launch_timeout)
            else:
                self._cleanup_stale_xcodebuild(udid)
                direct = self._launch_installed(udid, record)
                if direct:
                    return direct
                try:
                    command, env = self._command(udid)
                except Exception as exc:
                    self.last_error = str(exc)
                    self.last_launch_failure = now
                    return None, self.last_error
                self.log_path.write_text("", encoding="utf-8")
                handle = open(str(self.log_path), "ab")
                try:
                    self.process = subprocess.Popen(
                        command, stdout=handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                        env=env, start_new_session=True, cwd=str(ROOT),
                    )
                except OSError as exc:
                    handle.close()
                    self.last_error = "启动 xcodebuild 失败：%s" % exc
                    self.last_launch_failure = now
                    return None, self.last_error
                handle.close()
                self.started_at = time.time()
                self.last_error = None
                self.log("已启动 WDA xcodebuild（PID %s，日志 %s）" % (self.process.pid, self.log_path))
                deadline = self.started_at + self.config.launch_timeout
            while time.time() < deadline:
                process = self.process
                if process is not None and process.poll() is not None:
                    tail = _tail(self.log_path, 20)
                    if self.config.installed_runner and "exited with code 74" in tail:
                        # Installation succeeded, but the XCTest IDE channel failed.
                        try:
                            fresh = find_device_record(udid)
                        except RuntimeError:
                            fresh = None
                        direct = self._launch_installed(udid, fresh)
                        if direct:
                            return direct
                    self.last_error = "WDA 启动进程已退出（code %s）：%s" % (process.returncode, tail)
                    self.last_launch_failure = time.time()
                    self.log(self.last_error)
                    return None, self.last_error
                url, status, _all = find_ready_wda(candidates_fn(), timeout=1.0, total_timeout=3.0)
                if url and status and status.get("ready"):
                    self.last_error = None
                    self.log("WDA 已就绪：%s（%s）" % (url, status.get("version") or "?"))
                    return url, status
                time.sleep(1.5)
            if self.process is not None:
                self._stop(self.process)
            self.last_error = "等待 WDA 启动超时（%ss）：%s" % (self.config.launch_timeout, _tail(self.log_path, 20))
            self.last_launch_failure = time.time()
            self.log(self.last_error)
            return None, self.last_error

    @staticmethod
    def _cleanup_stale_xcodebuild(udid):
        """Terminate WDA xcodebuild processes left over from a previous run/USB link."""
        try:
            result = subprocess.run(["/bin/ps", "ax", "-o", "pid=,command="], stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, timeout=5, text=True, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return
        pids = []
        for line in result.stdout.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2 or not parts[0].isdigit():
                continue
            pid, command = int(parts[0]), parts[1]
            if (os.path.basename(command.split()[0]) == "xcodebuild" and "WebDriverAgent" in command
                    and ("id=%s" % udid) in command and pid != os.getpid()):
                pids.append(pid)
        if not pids:
            return
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        deadline = time.time() + 4
        while time.time() < deadline:
            alive = []
            for pid in pids:
                try:
                    os.kill(pid, 0)
                    alive.append(pid)
                except OSError:
                    pass
            if not alive:
                return
            time.sleep(0.25)
        for pid in alive:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    @staticmethod
    def _stop(process):
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except OSError:
            try:
                process.terminate()
            except OSError:
                pass
        try:
            process.wait(timeout=5)
        except Exception:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except OSError:
                pass
