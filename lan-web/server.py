#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
IOStest LAN Web 控制台

- 不修改、不重启 macOS 端 App；
- 复用 App 已建立的 Appium 会话（127.0.0.1:4723）；
- 给局域网 Windows 浏览器提供：实时画面、点击/滑动/长按/按键、任务录制与循环执行。

任务数据保存在本目录 tasks_data.json，和 Mac 端 tasks_data.json 互相独立；
“导入 Mac 端任务”只是复制一份，不会改 Mac 端文件。
"""

import base64
import fcntl
from contextlib import contextmanager
import copy
import datetime
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import mjpeg
import proxy_bypass
from wireless import (
    AutomationConfig,
    WDALauncher,
    appium_is_ready,
    build_wireless_capabilities,
    classify_connection,
    ensure_appium_running,
    find_device_record,
    find_ready_wda,
    list_device_records,
    session_matches_target,
    wda_base_url,
    wda_status,
)

ROOT = Path(__file__).resolve().parent
AUTOMATION = AutomationConfig.load()
APPIUM = (os.environ.get("APPIUM_URL") or AUTOMATION.appium_url or "http://127.0.0.1:4723").rstrip("/")
APPIUM_LOG = Path(
    os.environ.get("APPIUM_LOG")
    or AUTOMATION.appium_log
    or str(Path.home() / "Library/Application Support/iOSStressTestTool/logs/appium-server.log")
)
AUTO_APPIUM_LOG = Path(AUTOMATION.auto_appium_log)
MAC_TASKS_FILE = Path(
    os.environ.get(
        "MAC_TASKS_FILE",
        str(Path.home() / "Library/Application Support/iOSStressTestTool/tasks_data.json"),
    )
)
TASKS_FILE = ROOT / "tasks_data.json"
PORT = int(os.environ.get("PORT", "8088"))
BIND = os.environ.get("BIND", "0.0.0.0")
TOKEN_FILE = ROOT / ".token"
URL_FILE = ROOT / ".url"
LOG_FILE = ROOT / ".server.log"
LAST_SESSION_FILE = ROOT / ".last_session"
SCREENSHOT_DIR = ROOT / "screenshots"

SESSION_RE = re.compile(r"Session created with session id: ([0-9a-fA-F-]{36})")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_log_lock = threading.Lock()

TOKEN = ""
STORE = None
RECORDING = None
RUN = None

EVENT_LABELS = {
    "click": "单击",
    "double_click": "双击",
    "long_press": "长按",
    "swipe": "滑动",
    "image_recognition_click": "图像识别点击",
    "ocr_text_click": "OCR文字点击",
    "popup_button": "弹窗按钮",
    "screenshot": "截图",
    "compare_screenshot": "对比截图",
    "kill_app": "终止应用",
    "launch_app": "启动应用",
    "custom": "自定义命令",
    "assert": "断言",
    "event_group": "事件组",
    "home_button": "Home键",
    "volume_up": "音量+",
    "volume_down": "音量-",
    "lock_screen": "锁屏",
    "shake": "摇晃",
}
SUPPORTED_TYPES = {
    "click", "double_click", "long_press", "swipe",
    "home_button", "volume_up", "volume_down", "lock_screen",
    "wait", "screenshot", "launch_app", "kill_app",
}
LOCATOR_STRATEGIES = ("accessibility_id", "label", "predicate", "class_chain", "xpath", "point")
BUTTON_TYPES = {
    "home_button": "home",
    "lock_screen": "lock",
    "volume_up": "volumeUp",
    "volume_down": "volumeDown",
}
APPLY_BUTTON_EVENT = {
    "home": "home_button",
    "lock": "lock_screen",
    "volumeUp": "volume_up",
    "volumeDown": "volume_down",
}


def log(msg):
    line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
    with _log_lock:
        print(line, flush=True)
        try:
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > 5 * 1024 * 1024:
                LOG_FILE.write_text("")
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id():
    return str(uuid.uuid4())


def load_token():
    env = (os.environ.get("LAN_TOKEN") or "").strip()
    if env:
        return env
    try:
        saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except OSError:
        pass
    token = secrets.token_urlsafe(9)
    try:
        TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
        TOKEN_FILE.chmod(0o600)
    except OSError:
        pass
    return token


def lan_ip():
    # A VPN/TUN default route can return a synthetic address such as 198.18.0.1.
    try:
        nwi = subprocess.check_output(["/usr/sbin/scutil", "--nwi"], text=True, timeout=3)
        ipv4 = nwi.split("IPv6 network interface information")[0]
        match = re.search(r"(?m)^\s*en\d+\s*:[^\n]*\n\s*address\s*:\s*([0-9.]+)", ipv4)
        if match:
            return match.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class AppiumError(Exception):
    def __init__(self, message, code="error", status=502):
        super().__init__(message)
        self.code = code
        self.status = status


def value_message(payload):
    if not isinstance(payload, dict):
        return ""
    value = payload.get("value")
    if isinstance(value, dict):
        return str(value.get("message") or value.get("error") or "").strip()
    if isinstance(value, str):
        return value.strip()
    return ""


def is_invalid_session(message):
    m = (message or "").lower()
    return (
        "invalid session id" in m
        or "session is either terminated or not started" in m
        or "no such session" in m
        or "session does not exist" in m
    )


def is_lost_connection(message):
    """Appium 无法连接 WDA 的典型错误（WDA 退出 / Wi-Fi 断开 / 手机休眠）。"""
    m = (message or "").lower()
    return any(fragment in m for fragment in (
        "could not proxy command to the remote server",
        "connect etimedout",
        "connect econnrefused",
        "connect ehostunreach",
        "econnreset",
        "socket hang up",
        "connection reset",
        "broken pipe",
        "instrumentation process is not running",
        "webdriveragent is not running",
        "unable to connect to wda",
    ))


def appium_http(method, url, body=None, timeout=20.0):
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, {"value": raw.decode("utf-8", "replace")}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            payload = {"value": raw.decode("utf-8", "replace")}
        return exc.code, payload
    except urllib.error.URLError as exc:
        raise AppiumError(
            "连不上 Appium（%s）：%s。请确认 Mac 端程序还开着。" % (APPIUM, exc.reason),
            "appium_down",
            503,
        )
    except (TimeoutError, socket.timeout):
        raise AppiumError("Appium 响应超时", "appium_timeout", 504)


SHARED_DIR = Path.home() / "Library/Application Support/iOSStressTestTool"
SHARED_SESSION = SHARED_DIR / "wireless-session.id"


@contextmanager
def session_creation_lock():
    if not AUTOMATION.can_create_wireless:
        yield
        return
    SHARED_DIR.mkdir(parents=True, exist_ok=True)
    with (SHARED_DIR / "session-create.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def shared_candidate():
    try:
        return str(uuid.UUID(SHARED_SESSION.read_text().strip()))
    except (OSError, ValueError):
        return None


class Hub:
    def __init__(self):
        self.lock = threading.RLock()
        self.discover_lock = threading.Lock()
        self.meta_lock = threading.Lock()
        self.session = None
        self.session_origin = None
        self.session_wda_url = None
        self.session_caps = {}
        self._caps_cache = {}
        self._devices_cache = (0.0, None, None)
        self._wda_cache = {"key": None, "at": 0.0, "value": None}
        self._appium_cache = {"at": 0.0, "value": None}
        self.last_auto_attempt = 0.0
        self.wda_launcher = WDALauncher(AUTOMATION, log)
        try:
            saved = LAST_SESSION_FILE.read_text(encoding="utf-8").strip()
            if saved:
                self.session = saved
        except OSError:
            pass
        self.size = None
        self.validated = 0.0
        self.last_error = None

    def log_candidates(self, limit=12):
        seen, ordered = set(), []
        for path in (APPIUM_LOG, AUTO_APPIUM_LOG):
            try:
                size = path.stat().st_size
                with open(path, "rb") as f:
                    # Appium 日志会持续增长；会话创建行可能在文件很靠前的位置。
                    # 正常不超过几十 MB，整文件读一次足够；超大时只读尾部。
                    if size > 20_000_000:
                        f.seek(size - 20_000_000)
                    text = f.read().decode("utf-8", "replace")
            except OSError:
                continue
            for sid in reversed(SESSION_RE.findall(text)):
                if sid not in seen:
                    seen.add(sid)
                    ordered.append(sid)
        return ordered[:limit]

    def _session_capabilities(self, sid, fresh=False):
        if not sid:
            return {}
        if not fresh and sid in self._caps_cache:
            return self._caps_cache[sid]
        try:
            status, payload = appium_http(
                "GET", "%s/session/%s" % (APPIUM, sid), timeout=8.0
            )
        except AppiumError:
            return {}
        value = payload.get("value") if isinstance(payload, dict) else None
        capabilities = value if status < 400 and isinstance(value, dict) else {}
        if capabilities:
            self._caps_cache[sid] = capabilities
        return capabilities

    def _validate(self, sid):
        status, payload = appium_http(
            "GET", "%s/session/%s/window/rect" % (APPIUM, sid), timeout=6.0
        )
        if status >= 400:
            return None
        value = payload.get("value") if isinstance(payload, dict) else None
        if (
            isinstance(value, dict)
            and isinstance(value.get("width"), (int, float))
            and isinstance(value.get("height"), (int, float))
        ):
            return int(value["width"]), int(value["height"])
        return None

    def _usable_session(self, sid):
        """Validate an Appium session and make sure it belongs to the configured target."""
        capabilities = self._session_capabilities(sid)
        if AUTOMATION.mode == "wifi" and not AUTOMATION.udid:
            return None
        if not capabilities:
            # 旧日志里的会话可能属于另一个 Appium 实例；不能据此判定串设备。
            return None
        if AUTOMATION.udid and not session_matches_target(capabilities, AUTOMATION.udid):
            found = (capabilities or {}).get("udid") or "未知设备"
            self.last_error = (
                "发现 Appium 会话属于 %s，但已配置目标 UDID 为 %s；为避免串设备已跳过"
                % (found, AUTOMATION.udid)
            )
            return None
        wda = capabilities.get("webDriverAgentUrl") or capabilities.get("appium:webDriverAgentUrl")
        if AUTOMATION.mode == "usb" and wda:
            return None
        if AUTOMATION.mode == "wifi" and not wda:
            return None
        if wda and AUTOMATION.wda_host and wda.rstrip("/") not in AUTOMATION.candidate_wda_urls():
            return None
        try:
            size = self._validate(sid)
        except AppiumError as exc:
            # 换线/断网时 Appium 可能还挂着旧 WDA 请求，window/rect 超时即视为失效会话。
            log("校验 Appium 会话 %s…失败（%s），按失效处理" % (sid[:8], exc.code))
            return None
        if not size:
            self._caps_cache.pop(sid, None)
            return None
        return size, capabilities

    def _remember_session(self, sid, size, capabilities, origin):
        self.session = sid
        self.size = size
        self.session_caps = capabilities or {}
        self.session_origin = origin
        self.session_wda_url = (
            self.session_caps.get("webDriverAgentUrl")
            or self.session_caps.get("appium:webDriverAgentUrl")
            or self.session_wda_url
        )
        self.validated = time.time()
        self.last_error = None
        try:
            if self.session_wda_url and AUTOMATION.can_create_wireless:
                temp = SHARED_SESSION.with_suffix(".tmp")
                temp.write_text(sid, encoding="utf-8")
                temp.replace(SHARED_SESSION)
            LAST_SESSION_FILE.write_text(sid + "\n", encoding="utf-8")
        except OSError:
            pass

    def _drop_session(self):
        self.session = None
        self.session_origin = None
        self.session_wda_url = None
        self.session_caps = {}
        self.size = None
        self.validated = 0.0

    def _device_records(self, force=False):
        now = time.time()
        with self.meta_lock:
            cached_at, records, error = self._devices_cache
            if not force and records is not None and now - cached_at < 8.0:
                return records, error
        try:
            records, error = list_device_records(timeout=15), None
        except Exception as exc:
            records, error = [], str(exc)
        with self.meta_lock:
            self._devices_cache = (time.time(), records, error)
        return records, error

    def _device_record(self, udid, force=False):
        if not udid:
            return None
        records, _error = self._device_records(force=force)
        return find_device_record(udid, records)

    def _create_wireless_session(self):
        """Connect Appium to an already-running (or auto-started) Wi-Fi WDA."""
        if not AUTOMATION.can_create_wireless:
            raise AppiumError(
                "没有可复用的 Appium 会话，且未配置无线目标 UDID；无法创建 Wi-Fi 会话",
                "no_session", 503,
            )
        appium_host = (urlparse(APPIUM).hostname or "").lower()
        try:
            ensure_appium_running(AUTOMATION, log)
        except Exception as exc:
            raise AppiumError(str(exc), "appium_down", 503)

        record = self._device_record(AUTOMATION.udid, force=True)
        if (record and AUTOMATION.installed_runner and record.get("pairingState") == "paired"
                and record.get("tunnelState") in ("disconnected", "connecting")):
            # Discovery can precede tunnel creation after a network change.
            try:
                subprocess.run(["/usr/bin/xcrun", "devicectl", "device", "info", "lockState",
                                "--device", AUTOMATION.udid, "--timeout", "6"], timeout=8,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError):
                pass
            record = self._device_record(AUTOMATION.udid, force=True)
            if not record or record.get("tunnelState") != "connected":
                raise AppiumError("目标手机配对隧道尚未连接，稍后自动重试", "tunnel_pending", 503)
        urls = AUTOMATION.candidate_wda_urls(None if AUTOMATION.wda_host else record)
        if not urls:
            raise AppiumError(
                "未配置 WDA 地址，且 devicectl 也没有返回目标手机的主机名",
                "no_session", 503,
            )
        url, status, _all = find_ready_wda(urls, timeout=1.5, total_timeout=5.0, record=record)
        if not url and (record or {}).get("tunnelState") == "unavailable":
            raise AppiumError("目标 iPhone 离线，请解锁并检查 Wi-Fi 与 Xcode 配对", "device_offline", 503)
        if not url:
            log("WDA 无线未就绪，尝试启动：%s" % ", ".join(urls[:3]))
            url, launch_result = self.wda_launcher.ensure_started(
                AUTOMATION.udid,
                lambda: AUTOMATION.candidate_wda_urls(
                    None if AUTOMATION.wda_host else self._device_record(AUTOMATION.udid, force=True)
                ), record=record,
            )
            if not url:
                detail = launch_result or (
                    (status or {}).get("error") if isinstance(status, dict) else ""
                )
                raise AppiumError(
                    "WDA 无线不可用：%s" % (detail or "WDA /status 未 ready"),
                    "no_session", 503,
                )
        platform_version = (
            AUTOMATION.platform_version
            or (record or {}).get("osVersion")
            or ""
        )
        capabilities = build_wireless_capabilities(
            AUTOMATION, AUTOMATION.udid, platform_version, url
        )
        http_status, payload, message = 0, {}, ""
        for attempt in (0, 1):
            log("创建无线 Appium 会话: udid=%s, wda=%s%s" % (
                AUTOMATION.udid, url, "（重试）" if attempt else ""
            ))
            http_status, payload = appium_http(
                "POST", "%s/session" % APPIUM,
                {"capabilities": {"alwaysMatch": capabilities}}, timeout=150.0,
            )
            if http_status < 400:
                break
            message = value_message(payload) or ("HTTP %s" % http_status)
            lowered = message.lower()
            lan_failure = any(token in lowered for token in (
                "ehostunreach", "econnrefused", "etimedout",
            ))
            if (attempt == 0 and lan_failure and AUTOMATION.auto_start_appium
                    and appium_host in ("127.0.0.1", "localhost", "::1")):
                log("Appium 进程无法访问无线 WDA，尝试重启为由 lan-web 管理的本地 Appium…")
                try:
                    ensure_appium_running(AUTOMATION, log, restart_existing=True)
                    continue
                except Exception as exc:
                    message += "；自动重启 Appium 失败：%s" % exc
                    break
            break
        if http_status >= 400:
            raise AppiumError("创建无线 Appium 会话失败：%s" % message, "no_session", 503)
        value = payload.get("value") if isinstance(payload, dict) else None
        sid = value.get("sessionId") if isinstance(value, dict) else None
        if not sid:
            raise AppiumError("Appium 创建无线会话没有返回 sessionId", "no_session", 503)
        size = self._validate(sid)
        if not size:
            raise AppiumError("无线 Appium 会话已创建但无法读取窗口尺寸", "no_session", 503)
        returned_caps = value.get("capabilities") if isinstance(value, dict) else None
        actual_caps = returned_caps if isinstance(returned_caps, dict) and returned_caps else capabilities
        actual_caps.setdefault("udid", AUTOMATION.udid)
        actual_caps.setdefault("webDriverAgentUrl", url)
        self.session_wda_url = url
        self._caps_cache[sid] = actual_caps
        log("已创建无线 Appium 会话 %s…（%s×%s pt，%s）" % (sid[:8], size[0], size[1], url))
        return sid, size, actual_caps

    def discover(self, allow_create=True):
        with self.discover_lock, session_creation_lock():
            dropped = set()
            if self.session:
                usable = self._usable_session(self.session)
                if usable:
                    if not self.session_origin:
                        self._remember_session(self.session, *usable, "existing")
                    else:
                        self.size, self.session_caps = usable
                        self.validated = time.time()
                    return self.session
                dropped.add(self.session)
                self._drop_session()

            candidate = shared_candidate() if AUTOMATION.can_create_wireless else None
            for sid in dict.fromkeys([candidate] + self.log_candidates()):
                if not sid or sid in dropped:
                    continue
                usable = self._usable_session(sid)
                if usable:
                    size, capabilities = usable
                    origin = "existing"
                    if capabilities.get("webDriverAgentUrl") or capabilities.get("appium:webDriverAgentUrl"):
                        origin = "existing_wireless"
                    self._remember_session(sid, size, capabilities, origin)
                    log("已连接 Appium 会话 %s…（%s×%s pt）" % (sid[:8], size[0], size[1]))
                    return sid

            if allow_create and AUTOMATION.can_create_wireless:
                try:
                    sid, size, capabilities = self._create_wireless_session()
                    self._remember_session(sid, size, capabilities, "wireless_direct")
                    return sid
                except AppiumError as exc:
                    self.last_error = str(exc)
                    raise

            msg = self.last_error or (
                "没有可用的 Appium 会话：请保持 Mac 端程序打开并在预览页建立一次会话，"
                "或配置无线目标 UDID/WDA 地址后由 lan-web 创建 Wi-Fi 会话。"
            )
            self.last_error = msg
            raise AppiumError(msg, "no_session", 503)

    def get(self, force=False, allow_create=True):
        with self.lock:
            if self.session and not force and (time.time() - self.validated) < 20:
                return self.session
            return self.discover(allow_create=allow_create)

    def session_call(self, suffix, method="GET", body=None, timeout=20.0):
        with self.lock:
            for attempt in (0, 1):
                sid = self.get(force=(attempt == 1))
                try:
                    status, payload = appium_http(
                        method, "%s/session/%s%s" % (APPIUM, sid, suffix), body, timeout
                    )
                except AppiumError as exc:
                    if exc.code not in ("appium_timeout", "appium_down"):
                        raise
                    self._drop_session()
                    self.last_error = str(exc)
                    if attempt == 0 and self._safe_to_retry(suffix, method, body):
                        continue
                    if attempt == 0 and AUTOMATION.can_create_wireless:
                        threading.Thread(target=connect_session_async, daemon=True).start()
                    raise
                if status < 400:
                    self.validated = time.time()
                    return payload.get("value") if isinstance(payload, dict) else None
                message = value_message(payload)
                invalid = is_invalid_session(message)
                lost = is_lost_connection(message)
                if invalid or lost:
                    self._drop_session()
                    self.last_error = (
                        "Appium 会话已失效，正在重新建立…" if invalid
                        else "自动化连接中断，正在重新建立会话…"
                    )
                    if attempt == 0:
                        # 读操作/查询可以安全重试；手势等有副作用的操作只在明确
                        # invalid session（命令未执行）时重试，连接中断则先重启会话，
                        # 把本次动作报错给调用方，避免重复点击/输入。
                        if invalid or self._safe_to_retry(suffix, method, body):
                            continue
                        self.last_error = "自动化连接中断，正在后台重建 Appium 会话"
                        threading.Thread(target=connect_session_async, daemon=True).start()
                        raise AppiumError(
                            "设备连接中断，未自动重试本次操作（避免重复执行）：%s" % message,
                            "session_lost",
                            503,
                        )
                raise AppiumError(
                    message or ("Appium 返回 HTTP %s" % status),
                    "appium_error",
                    502 if status >= 500 else 400,
                )
            raise AppiumError("Appium 会话已失效，且没有找到新会话", "no_session", 503)

    @staticmethod
    def _safe_to_retry(suffix, method, body):
        if method == "GET" or suffix in ("/window/rect", "/element", "/elements"):
            return True
        if suffix == "/execute/sync" and isinstance(body, dict):
            script = body.get("script")
            if script in ("mobile: activeAppInfo", "mobile: queryAppState"):
                return True
            if script == "mobile: alert":
                args = body.get("args") or []
                payload = args[0] if args and isinstance(args[0], dict) else {}
                return payload.get("action") == "getButtons"
        return False

    def _probe_wda(self, record, urls, source):
        key = (tuple(urls), source, (record or {}).get("tunnelIPAddress"))
        now = time.time()
        if self._wda_cache.get("key") == key and now - self._wda_cache.get("at", 0.0) < 5.0:
            return self._wda_cache["value"]
        ready_url, first, all_statuses = find_ready_wda(urls, timeout=1.0, total_timeout=3.0, record=record)
        if ready_url:
            status = next((s for s in all_statuses if s.get("url") == ready_url), first)
            value = dict(status or {})
            value["source"] = source
        elif first:
            value = dict(first)
            value["source"] = source
        else:
            value = {
                "url": "", "reachable": False, "ready": False, "state": "",
                "message": "", "version": "", "osVersion": "", "iosIP": "",
                "error": "未配置 WDA 地址，且没有可探测的目标", "checkedAt": None,
                "source": source,
            }
        if not value.get("ready") and self.wda_launcher.last_error:
            value["launchError"] = self.wda_launcher.last_error
        with self.meta_lock:
            self._wda_cache = {"key": key, "at": time.time(), "value": value}
        return value

    def _probe_appium(self):
        now = time.time()
        with self.meta_lock:
            if now - self._appium_cache.get("at", 0.0) < 5.0 and self._appium_cache.get("value"):
                return dict(self._appium_cache["value"])
        result = {"url": APPIUM, "reachable": False, "ready": False, "version": "", "error": None}
        try:
            status, payload = appium_http("GET", APPIUM + "/status", timeout=2.0)
            result["reachable"] = True
            value = payload.get("value") if isinstance(payload, dict) else None
            if status < 400 and isinstance(value, dict):
                result["ready"] = bool(value.get("ready"))
                result["version"] = str((value.get("build") or {}).get("version") or "")
            else:
                result["error"] = value_message(payload) or ("HTTP %s" % status)
        except AppiumError as exc:
            result["error"] = str(exc)
        with self.meta_lock:
            self._appium_cache = {"at": time.time(), "value": dict(result)}
        return result

    def describe(self, sid, width, height):
        """Build the additive device / WDA / Appium section of /api/status."""
        capabilities = self._session_capabilities(sid) if sid else {}
        udid = (
            capabilities.get("udid")
            or capabilities.get("appium:udid")
            or AUTOMATION.udid
            or ""
        )
        record = self._device_record(udid)
        records, device_error = self._device_records()
        if record is None and udid:
            record = find_device_record(udid, records)

        if sid:
            connection_type = classify_connection(capabilities, record)
            if self.session_origin == "wireless_direct":
                connection_type = "wifi"
        else:
            transport = (record or {}).get("transportType") or ""
            connection_type = {"localNetwork": "wifi", "wired": "usb"}.get(transport, "unknown")

        if capabilities.get("webDriverAgentUrl") or capabilities.get("appium:webDriverAgentUrl"):
            wda_urls = [capabilities.get("webDriverAgentUrl") or capabilities.get("appium:webDriverAgentUrl")]
            wda_source = "session"
        elif sid:
            wda_urls = ["http://127.0.0.1:8100"]
            if connection_type == "wifi" or AUTOMATION.wireless_enabled:
                configured = AUTOMATION.candidate_wda_urls(record)
                wda_urls.extend(u for u in configured if u not in wda_urls)
            wda_source = "appium_local"
        else:
            wda_urls = AUTOMATION.candidate_wda_urls(None if AUTOMATION.wda_host else record)
            wda_source = "configured"
        wda = self._probe_wda(record, wda_urls, wda_source)
        appium = self._probe_appium()
        appium.update({
            "sessionActive": bool(sid),
            "sessionStatus": "active" if sid else "none",
            "sessionId": sid,
            "sessionOrigin": self.session_origin,
        })

        os_version = (
            (record or {}).get("osVersion")
            or capabilities.get("platformVersion")
            or capabilities.get("appium:platformVersion")
            or AUTOMATION.platform_version
            or None
        )
        device = {
            "width": int(width or 0),
            "height": int(height or 0),
            "udid": udid or None,
            "name": (record or {}).get("name") or capabilities.get("deviceName") or None,
            "model": (record or {}).get("model") or capabilities.get("modelName") or None,
            "modelName": (record or {}).get("model") or capabilities.get("modelName") or None,
            "productType": (record or {}).get("productType") or capabilities.get("productType") or None,
            "osVersion": str(os_version) if os_version is not None else None,
            "iosVersion": str(os_version) if os_version is not None else None,
            "connectionType": connection_type,
            "transport": (record or {}).get("transportType") or None,
            "physicalConnectionType": classify_connection({}, record),
            "tunnelState": (record or {}).get("tunnelState") or None,
            "wireless": connection_type == "wifi",
            "wdaUrl": wda.get("url") or None,
            "deviceError": device_error,
        }
        return {
            "device": device,
            "wda": wda,
            "appium": appium,
            "config": AUTOMATION.describe(),
        }

    def rect(self):
        value = self.session_call("/window/rect", timeout=6.0)
        if (
            isinstance(value, dict)
            and isinstance(value.get("width"), (int, float))
            and isinstance(value.get("height"), (int, float))
        ):
            self.size = (int(value["width"]), int(value["height"]))
        if not self.size:
            raise AppiumError("拿不到设备分辨率", "no_size", 503)
        return self.size

    def resolution(self):
        try:
            w, h = self.rect()
            return "%dx%d" % (w, h)
        except AppiumError:
            return "390x844"

    def _clamp(self, x, y):
        if not self.size:
            self.rect()
        w, h = self.size or (390, 844)
        return max(0, min(w - 1, int(x))), max(0, min(h - 1, int(y)))

    def tap_point(self, x, y):
        with self.lock:
            x, y = self._clamp(x, y)
            self.session_call(
                "/execute/sync", "POST",
                {"script": "mobile: tap", "args": [{"x": x, "y": y}]},
            )
            return x, y

    def double_tap_point(self, x, y):
        with self.lock:
            x, y = self._clamp(x, y)
            self.session_call(
                "/execute/sync", "POST",
                {"script": "mobile: doubleTap", "args": [{"x": x, "y": y}]},
            )
            return x, y

    def long_press_point(self, x, y, duration=1.0):
        with self.lock:
            x, y = self._clamp(x, y)
            self.session_call(
                "/execute/sync", "POST",
                {"script": "mobile: touchAndHold",
                 "args": [{"x": x, "y": y, "duration": float(duration)}]},
            )
            return x, y

    def swipe_points(self, from_x, from_y, to_x, to_y, duration=0.5):
        with self.lock:
            from_x, from_y = self._clamp(from_x, from_y)
            to_x, to_y = self._clamp(to_x, to_y)
            self.session_call(
                "/execute/sync", "POST",
                {"script": "mobile: dragFromToForDuration",
                 "args": [{"fromX": from_x, "fromY": from_y,
                           "toX": to_x, "toY": to_y,
                           "duration": float(duration)}]},
            )
            return from_x, from_y, to_x, to_y

    def press_button(self, name):
        with self.lock:
            return self.session_call(
                "/execute/sync", "POST",
                {"script": "mobile: pressButton", "args": [{"name": name}]},
            )

    # ---- 控件定位 ----

    @staticmethod
    def _element_ref(value):
        if not isinstance(value, dict):
            return None
        return (
            value.get("element-6066-11e4-a52e-4f735466cecf")
            or value.get("ELEMENT")
        )

    def find_element(self, locator):
        if not isinstance(locator, dict):
            return None
        strategy = str(locator.get("strategy") or "")
        if strategy in ("", "point"):
            return None
        value = str(locator.get("value") or "").strip()
        if not value:
            return None
        using = {
            "accessibility_id": "accessibility id",
            "label": "-ios predicate string",
            "predicate": "-ios predicate string",
            "class_chain": "-ios class chain",
            "xpath": "xpath",
        }.get(strategy, "-ios predicate string")
        if strategy == "label":
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            value = 'label == "%s"' % escaped
        body = {"using": using, "value": value}
        index = _int(locator.get("index"))
        try:
            if index is not None and index >= 0:
                values = self.session_call("/elements", "POST", body, timeout=15.0)
                if not isinstance(values, list) or index >= len(values):
                    return None
                return self._element_ref(values[index])
            element = self.session_call("/element", "POST", body, timeout=15.0)
            return self._element_ref(element)
        except AppiumError as exc:
            text = str(exc).lower()
            if exc.status == 404 or "no such element" in text or "could not be located" in text:
                return None
            raise

    def click_element(self, element_id):
        with self.lock:
            return self.session_call("/element/%s/click" % element_id, "POST", {})

    def element_rect(self, element_id):
        value = self.session_call("/element/%s/rect" % element_id)
        return value if isinstance(value, dict) else {}

    def tap_fraction(self, fx, fy):
        w, h = self.rect()
        x = max(0, min(w - 1, int(round(fx * w))))
        y = max(0, min(h - 1, int(round(fy * h))))
        self.tap_point(x, y)
        return x, y

    def long_press_fraction(self, fx, fy, duration):
        w, h = self.rect()
        x = max(0, min(w - 1, int(round(fx * w))))
        y = max(0, min(h - 1, int(round(fy * h))))
        self.long_press_point(x, y, duration)
        return x, y

    def swipe_fraction(self, from_fx, from_fy, to_fx, to_fy, duration):
        w, h = self.rect()
        fx1 = max(0, min(w - 1, int(round(from_fx * w))))
        fy1 = max(0, min(h - 1, int(round(from_fy * h))))
        fx2 = max(0, min(w - 1, int(round(to_fx * w))))
        fy2 = max(0, min(h - 1, int(round(to_fy * h))))
        self.swipe_points(fx1, fy1, fx2, fy2, duration)
        return fx1, fy1, fx2, fy2


HUB = Hub()
MJPEG_PORT = int(os.environ.get("IOS_MJPEG_PORT", "9100"))
VIDEO = mjpeg.Relay(lambda: mjpeg.open_camera(AUTOMATION.udid, MJPEG_PORT))


def _num(value, default=None):
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value, default=None):
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def clamp_delay(value):
    n = _num(value, 1.0)
    if n is None:
        n = 1.0
    return max(0.0, min(60.0, float(n)))


def normalize_locator(raw):
    if not isinstance(raw, dict):
        return None
    strategy = str(raw.get("strategy") or "predicate").strip()
    if strategy not in LOCATOR_STRATEGIES:
        strategy = "predicate"
    timeout = _num(raw.get("timeout"), 5.0)
    if timeout is None:
        timeout = 5.0
    index = _int(raw.get("index"))
    if index is not None and index < 0:
        index = None
    return {
        "strategy": strategy,
        "value": str(raw.get("value") or "").strip(),
        "index": index,
        "timeout": max(0.2, min(120.0, float(timeout))),
        "x": _int(raw.get("x")),
        "y": _int(raw.get("y")),
    }


def normalize_event(raw):
    raw = raw if isinstance(raw, dict) else {}
    event = {
        "id": str(raw.get("id") or new_id()),
        "type": str(raw.get("type") or "click"),
        "remark": str(raw.get("remark") or ""),
        "delay": clamp_delay(raw.get("delay")),
        "isEnabled": bool(raw.get("isEnabled", True)),
        "allowFallback": bool(raw.get("allowFallback", True)),
        "x": _int(raw.get("x")),
        "y": _int(raw.get("y")),
        "startX": _int(raw.get("startX")),
        "startY": _int(raw.get("startY")),
        "endX": _int(raw.get("endX")),
        "endY": _int(raw.get("endY")),
        "swipeDuration": max(0.1, min(60.0, _num(raw.get("swipeDuration"), 0.5) or 0.5)),
        "pressDuration": max(0.1, min(60.0, _num(raw.get("pressDuration"), 1.0) or 1.0)),
        "waitDuration": max(0.1, min(3600.0, _num(raw.get("waitDuration"), 1.0) or 1.0)),
        "similarity": _int(raw.get("similarity"), 80),
        "screenshotType": str(raw.get("screenshotType") or "none"),
        "executionMode": str(raw.get("executionMode") or "sequence"),
        "recordedAt": str(raw.get("recordedAt") or now_iso()),
        "resolution": raw.get("resolution"),
        "deviceUDID": raw.get("deviceUDID"),
        "locator": normalize_locator(raw.get("locator")),
        "bundleIdentifier": raw.get("bundleIdentifier"),
        "templateName": raw.get("templateName"),
        "targetText": raw.get("targetText"),
        "customCommand": raw.get("customCommand"),
        "assertType": raw.get("assertType"),
        "assertTarget": raw.get("assertTarget"),
        "popupButtonText": raw.get("popupButtonText"),
        "popupTimeout": _num(raw.get("popupTimeout")),
        "popupInterval": _num(raw.get("popupInterval")),
        "childEvents": raw.get("childEvents"),
    }
    return event


def event_desc(event):
    locator = event.get("locator")
    if (
        isinstance(locator, dict)
        and locator.get("strategy") not in (None, "", "point")
        and str(locator.get("value") or "").strip()
    ):
        return "控件 %s: %s" % (locator.get("strategy"), locator.get("value"))
    typ = str(event.get("type") or "")
    if typ == "wait":
        return "等待 %.1fs" % (_num(event.get("waitDuration"), 1.0) or 1.0)
    if typ == "screenshot":
        return "截图"
    if typ in ("launch_app", "kill_app"):
        return "%s %s" % (EVENT_LABELS.get(typ, typ), event.get("bundleIdentifier") or "")
    remark = str(event.get("remark") or "").strip()
    if remark:
        return remark
    x, y = event.get("x"), event.get("y")
    if typ == "click":
        return "点击 (%s, %s)" % (x, y)
    if typ == "double_click":
        return "双击 (%s, %s)" % (x, y)
    if typ == "long_press":
        return "长按 (%s, %s)" % (x, y)
    if typ == "swipe":
        return "滑动 (%s,%s) -> (%s,%s)" % (
            event.get("startX"), event.get("startY"),
            event.get("endX"), event.get("endY"),
        )
    return EVENT_LABELS.get(typ, typ)


def parse_source(xml):
    if not isinstance(xml, str) or not xml.strip():
        return []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    nodes = []
    for elem in root.iter():
        attrs = elem.attrib
        nodes.append({
            "tag": elem.tag,
            "type": attrs.get("type") or elem.tag,
            "name": attrs.get("name") or "",
            "label": attrs.get("label") or "",
            "value": attrs.get("value") or "",
            "x": _int(attrs.get("x"), 0) or 0,
            "y": _int(attrs.get("y"), 0) or 0,
            "width": _int(attrs.get("width"), 0) or 0,
            "height": _int(attrs.get("height"), 0) or 0,
            "enabled": (attrs.get("enabled") or "true") == "true",
            "visible": (attrs.get("visible") or "true") == "true",
        })
        if len(nodes) >= 3000:
            break
    return nodes


class TaskStore:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.tasks = []
        self.load()

    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.tasks = []
            return
        except Exception as exc:
            log("读取网页任务失败：%r" % exc)
            self.tasks = []
            return
        if isinstance(data, dict) and isinstance(data.get("tasks"), list):
            self.tasks = data["tasks"]
        else:
            self.tasks = []

    def save(self):
        payload = {"tasks": self.tasks, "version": "1.0", "lastModified": now_iso()}
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _find(self, task_id):
        for t in self.tasks:
            if str(t.get("id")) == str(task_id):
                return t
        return None

    def _find_event(self, task, event_id):
        for e in task.get("events") or []:
            if str(e.get("id")) == str(event_id):
                return e
        return None

    def list_tasks(self):
        with self.lock:
            return copy.deepcopy(self.tasks)

    def get_task(self, task_id):
        with self.lock:
            t = self._find(task_id)
            return copy.deepcopy(t) if t else None

    def create_task(self, name, group, loop_count):
        with self.lock:
            task = {
                "id": new_id(),
                "name": str(name or "").strip() or "新任务",
                "group": str(group or "").strip() or "默认分组",
                "loopCount": max(1, min(9999, _int(loop_count, 1) or 1)),
                "events": [],
                "deviceUDID": None,
                "isEnabled": True,
                "createdAt": now_iso(),
                "updatedAt": now_iso(),
            }
            self.tasks.append(task)
            self.save()
            return copy.deepcopy(task)

    def update_task(self, task_id, fields):
        with self.lock:
            t = self._find(task_id)
            if not t:
                return None
            if "name" in fields:
                t["name"] = str(fields.get("name") or "").strip() or "未命名任务"
            if "group" in fields:
                t["group"] = str(fields.get("group") or "").strip() or "默认分组"
            if "loopCount" in fields:
                t["loopCount"] = max(1, min(9999, _int(fields.get("loopCount"), 1) or 1))
            if "isEnabled" in fields:
                t["isEnabled"] = bool(fields.get("isEnabled"))
            t["updatedAt"] = now_iso()
            self.save()
            return copy.deepcopy(t)

    def delete_task(self, task_id):
        with self.lock:
            t = self._find(task_id)
            if not t:
                return False
            self.tasks.remove(t)
            self.save()
            return True

    def append_event(self, task_id, event):
        with self.lock:
            t = self._find(task_id)
            if not t:
                return None
            ev = normalize_event(event)
            t.setdefault("events", []).append(ev)
            t["updatedAt"] = now_iso()
            self.save()
            return copy.deepcopy(ev)

    def update_event(self, task_id, event_id, fields):
        with self.lock:
            t = self._find(task_id)
            if not t:
                return None
            e = self._find_event(t, event_id)
            if not e:
                return None
            editable = {
                "type", "remark", "delay", "isEnabled",
                "x", "y", "startX", "startY", "endX", "endY",
                "swipeDuration", "pressDuration", "waitDuration",
                "screenshotType", "bundleIdentifier", "locator", "allowFallback",
                "similarity", "templateName", "targetText",
                "popupButtonText", "popupTimeout", "popupInterval",
            }
            merged = dict(e)
            for key in editable:
                if key in fields:
                    merged[key] = fields.get(key)
            merged["id"] = e.get("id")
            merged["recordedAt"] = e.get("recordedAt") or now_iso()
            normalized = normalize_event(merged)
            e.clear()
            e.update(normalized)
            t["updatedAt"] = now_iso()
            self.save()
            return copy.deepcopy(e)

    def delete_event(self, task_id, event_id):
        with self.lock:
            t = self._find(task_id)
            if not t:
                return False
            e = self._find_event(t, event_id)
            if not e:
                return False
            t["events"].remove(e)
            t["updatedAt"] = now_iso()
            self.save()
            return True

    def move_event(self, task_id, event_id, direction):
        with self.lock:
            t = self._find(task_id)
            if not t:
                return None
            events = t.get("events") or []
            idx = None
            for i, e in enumerate(events):
                if str(e.get("id")) == str(event_id):
                    idx = i
                    break
            if idx is None:
                return None
            target = idx - 1 if direction == "up" else idx + 1
            if target < 0 or target >= len(events):
                return copy.deepcopy(events)
            events[idx], events[target] = events[target], events[idx]
            t["updatedAt"] = now_iso()
            self.save()
            return copy.deepcopy(events)

    def import_mac(self):
        try:
            data = json.loads(MAC_TASKS_FILE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ValueError("Mac 端没有找到任务文件：%s" % MAC_TASKS_FILE)
        except json.JSONDecodeError:
            raise ValueError("Mac 端任务文件正在写入，请稍后再试")
        incoming = data.get("tasks") if isinstance(data, dict) else None
        if not isinstance(incoming, list):
            raise ValueError("Mac 端任务格式不认识")
        added, skipped = 0, 0
        with self.lock:
            existing = set(str(t.get("id")) for t in self.tasks)
            for raw in incoming:
                if not isinstance(raw, dict):
                    continue
                tid = str(raw.get("id") or new_id())
                if tid in existing:
                    skipped += 1
                    continue
                task = {
                    "id": tid,
                    "name": str(raw.get("name") or "未命名任务"),
                    "group": str(raw.get("group") or "默认分组"),
                    "loopCount": max(1, min(9999, _int(raw.get("loopCount"), 1) or 1)),
                    "events": [normalize_event(e) for e in (raw.get("events") or []) if isinstance(e, dict)],
                    "deviceUDID": raw.get("deviceUDID"),
                    "isEnabled": bool(raw.get("isEnabled", True)),
                    "createdAt": str(raw.get("createdAt") or now_iso()),
                    "updatedAt": str(raw.get("updatedAt") or now_iso()),
                    "importedFrom": "mac",
                }
                self.tasks.append(task)
                existing.add(tid)
                added += 1
            if added:
                self.save()
        return added, skipped


class Recording:
    def __init__(self, store):
        self.store = store
        self.run = None
        self.lock = threading.RLock()
        self.task_id = None
        self.task_name = ""
        self.started_at = None
        self.last_at = None
        self.count = 0

    def active(self):
        with self.lock:
            return self.task_id is not None

    def _summary_locked(self):
        return {
            "active": self.task_id is not None,
            "taskId": self.task_id,
            "taskName": self.task_name,
            "count": self.count,
            "startedAt": (
                datetime.datetime.fromtimestamp(self.started_at, datetime.timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ")
                if self.started_at else None
            ),
            "startedAtEpoch": self.started_at,
            "elapsed": round(time.time() - self.started_at, 1) if self.started_at else 0,
        }

    def summary(self):
        with self.lock:
            return self._summary_locked()

    def start(self, task_id):
        if self.run and self.run.active():
            raise ValueError("任务执行中，不能开始录制")
        task = self.store.get_task(task_id)
        if not task:
            raise KeyError("任务不存在")
        with self.lock:
            if self.task_id:
                if str(self.task_id) == str(task_id):
                    return self._summary_locked()
                raise ValueError("已在录制另一个任务，请先停止")
            self.task_id = str(task_id)
            self.task_name = task.get("name") or ""
            self.started_at = time.time()
            self.last_at = None
            self.count = 0
            log("开始录制：%s" % self.task_name)
            return self._summary_locked()

    def stop(self):
        with self.lock:
            summary = self._summary_locked()
            summary["active"] = False
            self.task_id = None
            self.task_name = ""
            self.started_at = None
            self.last_at = None
            self.count = 0
            log("停止录制，本次 %d 步" % summary["count"])
            return summary

    def record(self, event_type, at=None, **fields):
        with self.lock:
            if not self.task_id:
                return None
            at = at or time.time()
            if self.last_at is None:
                delay = 1.0
            else:
                delay = max(0.3, min(5.0, at - self.last_at))
            event = dict(fields)
            event["type"] = event_type
            event["delay"] = round(delay, 2)
            event["recordedAt"] = now_iso()
            event["isEnabled"] = True
            saved = self.store.append_event(self.task_id, event)
            if not saved:
                self.task_id = None
                self.task_name = ""
                self.started_at = None
                self.last_at = None
                self.count = 0
                return None
            self.last_at = at
            self.count += 1
            return {
                "event": saved,
                "taskId": self.task_id,
                "count": self.count,
                "delay": event["delay"],
            }


class RunManager:
    def __init__(self, hub, store, recording):
        self.hub = hub
        self.store = store
        self.recording = recording
        self.lock = threading.RLock()
        self.state = None
        self.stop_flag = False
        self.thread = None

    def active(self):
        with self.lock:
            return bool(self.state and self.state.get("state") == "running")

    def _brief_locked(self):
        if not self.state:
            return None
        keys = ("id", "taskId", "taskName", "state", "mode", "eventId",
                "loop", "loops", "eventIndex", "totalEvents", "percent",
                "successes", "failures", "skipped", "startedAt",
                "finishedAt", "message", "lastScreenshot")
        return dict((k, self.state.get(k)) for k in keys)

    def brief(self):
        with self.lock:
            return self._brief_locked()

    def status(self):
        with self.lock:
            return copy.deepcopy(self.state) if self.state else None

    def start(self, task_id, loops=None):
        if self.recording.active():
            raise ValueError("正在录制，请先停止录制")
        task = self.store.get_task(task_id)
        if not task:
            raise KeyError("任务不存在")
        events = [e for e in (task.get("events") or []) if e.get("isEnabled", True)]
        if not events:
            raise ValueError("任务没有可执行的步骤")
        if loops is None:
            loops = task.get("loopCount") or 1
        loops = _int(loops, 1) or 1
        loops = max(1, min(9999, loops))
        with self.lock:
            if self.state and self.state.get("state") == "running":
                raise ValueError("已有任务在执行")
            self.stop_flag = False
            self.state = {
                "id": new_id(),
                "taskId": str(task_id),
                "taskName": task.get("name") or "未命名任务",
                "state": "running",
                "mode": "task",
                "eventId": None,
                "loop": 1,
                "loops": loops,
                "eventIndex": 0,
                "totalEvents": len(events),
                "percent": 0,
                "successes": 0,
                "failures": 0,
                "skipped": 0,
                "startedAt": now_iso(),
                "finishedAt": None,
                "message": "准备执行",
                "lastScreenshot": None,
                "logs": [],
            }
            self.thread = threading.Thread(
                target=self._run, args=(task, events, loops), daemon=True
            )
            self.thread.start()
            return self._brief_locked()

    def start_single(self, task_id, event_id):
        if self.recording.active():
            raise ValueError("正在录制，请先停止录制")
        task = self.store.get_task(task_id)
        if not task:
            raise KeyError("任务不存在")
        event = None
        for item in task.get("events") or []:
            if str(item.get("id")) == str(event_id):
                event = item
                break
        if not event:
            raise KeyError("步骤不存在")
        with self.lock:
            if self.state and self.state.get("state") == "running":
                raise ValueError("已有任务在执行")
            self.stop_flag = False
            self.state = {
                "id": new_id(),
                "taskId": str(task_id),
                "taskName": task.get("name") or "未命名任务",
                "state": "running",
                "mode": "single",
                "eventId": str(event_id),
                "loop": 1,
                "loops": 1,
                "eventIndex": 1,
                "totalEvents": 1,
                "percent": 0,
                "successes": 0,
                "failures": 0,
                "skipped": 0,
                "startedAt": now_iso(),
                "finishedAt": None,
                "message": "单步执行中",
                "lastScreenshot": None,
                "logs": [],
            }
            self.thread = threading.Thread(
                target=self._run_single, args=(task, event), daemon=True
            )
            self.thread.start()
            return self._brief_locked()

    def _run_single(self, task, event):
        try:
            self._log("单步执行「%s」· %s" % (task.get("name") or "", event_desc(event)))
            self._update(percent=10, message="单步执行中")
            status, message = self._execute(event)
            successes = 1 if status == "success" else 0
            failures = 1 if status == "failed" else 0
            skipped = 1 if status == "skipped" else 0
            if status == "success":
                self._log("  OK" + (("：" + message) if message else ""))
            else:
                self._log("  %s%s" % (status.upper(), ("：" + message) if message else ""))
            stopped = bool(self.stop_flag)
            if stopped:
                final = "stopped"
            elif status == "failed":
                final = "failed"
            else:
                final = "completed"
            if stopped:
                result = "已停止"
            elif status == "success":
                result = "成功"
            elif status == "skipped":
                result = "已跳过"
            else:
                result = "失败"
            summary = "单步%s：%s" % (result, event_desc(event))
            self._update(
                state=final,
                percent=100,
                successes=successes,
                failures=failures,
                skipped=skipped,
                finishedAt=now_iso(),
                message=summary,
            )
            self._log(summary)
        except Exception as exc:
            self._update(
                state="failed",
                finishedAt=now_iso(),
                message="单步异常：%s" % exc,
            )
            self._log("单步异常：%r" % exc)

    def stop(self):
        with self.lock:
            if self.state and self.state.get("state") == "running":
                self.stop_flag = True
                self.state["message"] = "正在停止…"
                return True
            return False

    def _log(self, msg):
        with self.lock:
            if not self.state:
                return
            self.state["logs"].append("%s %s" % (time.strftime("%H:%M:%S"), msg))
            if len(self.state["logs"]) > 500:
                del self.state["logs"][:100]

    def _update(self, **kwargs):
        with self.lock:
            if self.state:
                self.state.update(kwargs)

    def _should_stop(self):
        with self.lock:
            return self.stop_flag or not self.state or self.state.get("state") != "running"

    def _sleep(self, seconds):
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            if self._should_stop():
                return False
            time.sleep(min(0.1, max(0.01, end - time.time())))
        return True

    def _wait_for_element(self, locator):
        timeout = _num(locator.get("timeout"), 5.0)
        if timeout is None:
            timeout = 5.0
        timeout = max(0.2, min(120.0, float(timeout)))
        end = time.time() + timeout
        while time.time() < end:
            if self._should_stop():
                return None
            element = self.hub.find_element(locator)
            if element:
                return element
            time.sleep(0.25)
        return None

    def _execute(self, event):
        typ = str(event.get("type") or "")
        if typ not in SUPPORTED_TYPES:
            return "skipped", "网页版暂不支持"
        try:
            if typ == "wait":
                duration = _num(event.get("waitDuration"), 1.0)
                if duration is None:
                    duration = 1.0
                duration = max(0.1, min(3600.0, float(duration)))
                self._sleep(duration)
                return "success", "等待 %.1fs" % duration

            if typ == "screenshot":
                b64 = self.hub.session_call("/screenshot", timeout=30.0)
                data = base64.b64decode(b64)
                SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
                name = "shot_%s_%03d.png" % (
                    time.strftime("%Y%m%d_%H%M%S"),
                    int(time.time() * 1000) % 1000,
                )
                (SCREENSHOT_DIR / name).write_bytes(data)
                self._update(lastScreenshot=name)
                return "success", "截图已保存：%s" % name

            if typ in ("launch_app", "kill_app"):
                bundle = str(event.get("bundleIdentifier") or "").strip()
                if not bundle:
                    return "failed", "缺少 Bundle ID"
                script = "mobile: launchApp" if typ == "launch_app" else "mobile: terminateApp"
                with self.hub.lock:
                    self.hub.session_call(
                        "/execute/sync", "POST",
                        {"script": script, "args": [{"bundleId": bundle}]},
                    )
                return "success", None

            locator = event.get("locator")
            has_locator = (
                isinstance(locator, dict)
                and locator.get("strategy") not in (None, "", "point")
                and bool(str(locator.get("value") or "").strip())
            )

            allow_fallback = bool(event.get("allowFallback", True))

            if typ in ("click", "double_click", "long_press") and has_locator:
                element = self._wait_for_element(locator)
                if self._should_stop():
                    return "failed", "已停止等待控件，未执行点击"
                if element:
                    if typ == "click":
                        self.hub.click_element(element)
                    else:
                        rect = self.hub.element_rect(element)
                        cx = int(rect.get("x", 0) + rect.get("width", 0) / 2)
                        cy = int(rect.get("y", 0) + rect.get("height", 0) / 2)
                        if typ == "double_click":
                            self.hub.double_tap_point(cx, cy)
                        else:
                            self.hub.long_press_point(
                                cx, cy,
                                _num(event.get("pressDuration"), 1.0) or 1.0,
                            )
                    return "success", "控件已找到并执行"

                if not allow_fallback:
                    timeout = _num(locator.get("timeout"), 5.0) or 5.0
                    return "failed", "控件未找到（超时 %.1fs，未启用坐标回退）" % timeout

            fallback_note = None
            with self.hub.lock:
                if typ == "click":
                    x, y = _int(event.get("x")), _int(event.get("y"))
                    if x is None or y is None:
                        return "failed", (
                            "控件未找到，且没有回退坐标" if has_locator else "缺少坐标"
                        )
                    self.hub.tap_point(x, y)
                    if has_locator:
                        fallback_note = "控件未找到，回退坐标 (%d, %d)" % (x, y)
                elif typ == "double_click":
                    x, y = _int(event.get("x")), _int(event.get("y"))
                    if x is None or y is None:
                        return "failed", (
                            "控件未找到，且没有回退坐标" if has_locator else "缺少坐标"
                        )
                    self.hub.double_tap_point(x, y)
                    if has_locator:
                        fallback_note = "控件未找到，回退坐标 (%d, %d)" % (x, y)
                elif typ == "long_press":
                    x, y = _int(event.get("x")), _int(event.get("y"))
                    if x is None or y is None:
                        return "failed", (
                            "控件未找到，且没有回退坐标" if has_locator else "缺少坐标"
                        )
                    self.hub.long_press_point(
                        x, y, _num(event.get("pressDuration"), 1.0) or 1.0
                    )
                    if has_locator:
                        fallback_note = "控件未找到，回退坐标 (%d, %d)" % (x, y)
                elif typ == "swipe":
                    sx, sy = _int(event.get("startX")), _int(event.get("startY"))
                    ex, ey = _int(event.get("endX")), _int(event.get("endY"))
                    if None in (sx, sy, ex, ey):
                        return "failed", "缺少滑动坐标"
                    self.hub.swipe_points(
                        sx, sy, ex, ey,
                        _num(event.get("swipeDuration"), 0.5) or 0.5,
                    )
                elif typ in BUTTON_TYPES:
                    self.hub.press_button(BUTTON_TYPES[typ])
                else:
                    return "skipped", "网页版暂不支持"
            return "success", fallback_note
        except AppiumError as exc:
            return "failed", str(exc)
        except Exception as exc:
            return "failed", str(exc)

    def _run(self, task, events, loops):
        total = len(events)
        successes = failures = skipped = 0
        try:
            self._log("开始执行「%s」：%d 轮，%d 步" % (task.get("name") or "", loops, total))
            stopped = False
            for loop in range(1, loops + 1):
                if self._should_stop():
                    stopped = True
                    break
                self._update(
                    loop=loop,
                    eventIndex=0,
                    percent=round((loop - 1) * 100.0 / loops, 1),
                    message="循环 %d/%d" % (loop, loops),
                )
                self._log("循环 %d/%d 开始" % (loop, loops))
                for idx, ev in enumerate(events, start=1):
                    if self._should_stop():
                        stopped = True
                        break
                    percent = ((loop - 1) + (idx - 1) / float(total)) * 100.0 / loops
                    self._update(
                        eventIndex=idx,
                        percent=round(percent, 1),
                        message="循环 %d/%d · %d/%d %s" % (loop, loops, idx, total, event_desc(ev)),
                    )
                    self._log("循环 %d/%d · %d/%d %s" % (loop, loops, idx, total, event_desc(ev)))
                    status, message = self._execute(ev)
                    if status == "success":
                        successes += 1
                    elif status == "skipped":
                        skipped += 1
                    else:
                        failures += 1
                    self._update(successes=successes, failures=failures, skipped=skipped)
                    if status == "success":
                        self._log("  OK" + (("：" + message) if message else ""))
                    else:
                        self._log("  %s%s" % (status.upper(), ("：" + message) if message else ""))
                    if self._sleep(_num(ev.get("delay"), 1.0) or 0.0) is False:
                        stopped = True
                        break
                if stopped:
                    break
                self._log("循环 %d/%d 完成" % (loop, loops))
            final = "stopped" if stopped else "completed"
            summary = "执行结束：%s，成功 %d，失败 %d，跳过 %d" % (
                "已停止" if stopped else "已完成", successes, failures, skipped
            )
            self._update(
                state=final,
                percent=100,
                finishedAt=now_iso(),
                message=summary,
            )
            self._log(summary)
        except Exception as exc:
            self._update(
                state="failed",
                finishedAt=now_iso(),
                message="执行异常：%s" % exc,
            )
            self._log("执行异常：%r" % exc)


def keepalive():
    delay = 8
    failures = 0
    while True:
        time.sleep(delay)
        try:
            HUB.session_call("/window/rect", timeout=10.0)
            failures = 0
            delay = 60
        except Exception as exc:
            failures += 1
            delay = min(60, 15 * failures) if AUTOMATION.installed_runner else 60
            log("keepalive 失败，%s 秒后重试：%s" % (delay, exc))


def connect_session_async():
    try:
        HUB.get(force=True)
    except Exception as exc:
        log("后台建立自动化会话失败：%s" % exc)


class Handler(BaseHTTPRequestHandler):
    server_version = "IOStestLAN/0.3"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        path = urlparse(self.path).path
        if path in ("/api/screen.png", "/favicon.ico"):
            return
        log("%s %s" % (self.command, path))

    def _segments(self):
        return [s for s in urlparse(self.path).path.strip("/").split("/") if s]

    def _json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 2_000_000:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError("JSON 格式错误")
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    def _authorized(self, query):
        supplied = self.headers.get("X-Token") or (query.get("t") or [""])[0]
        return bool(supplied) and hmac.compare_digest(str(supplied), TOKEN)

    def _send_json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass

    def _send_bytes(self, data, content_type):
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Pragma", "no-cache")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:
            pass

    def _send_index(self):
        try:
            body = (ROOT / "index.html").read_bytes()
        except OSError:
            return self._send_json({"ok": False, "error": "index.html 缺失"}, 500)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' blob: data:; "
                "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass

    def _guard(self, query):
        if not self._authorized(query):
            self._send_json(
                {"ok": False, "error": "访问令牌无效，请用启动时打印的完整链接打开", "code": "unauthorized"},
                401,
            )
            return False
        return True

    def _reject_if_running(self):
        if RUN.active():
            self._send_json(
                {"ok": False, "error": "任务执行中，请先停止执行", "code": "running"}, 409
            )
            return True
        return False

    def _record_payload(self, response, recorded):
        if recorded:
            response["recorded"] = recorded["event"]
            response["recordedTaskId"] = recorded["taskId"]
            response["recordCount"] = recorded["count"]
        return response

    def _add_recorded_fields(self, task_id, fields):
        resolution = HUB.resolution()
        fields.setdefault("resolution", resolution)
        return fields

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path

        if path in ("/", "/index.html"):
            return self._send_index()
        if path == "/favicon.ico":
            return self._send_bytes(b"", "image/x-icon")
        if not path.startswith("/api/"):
            return self._send_json({"ok": False, "error": "not found"}, 404)
        if not self._guard(query):
            return

        if path == "/api/stream.mjpeg":
            if not AUTOMATION.can_create_wireless:
                return self._send_json({"ok": False, "code": "stream_unconfigured",
                                        "error": "请配置 Wi-Fi 或 auto 模式和目标 UDID"}, 503)
            return mjpeg.serve(self, VIDEO)

        if path == "/api/tasks":
            return self._send_json({"ok": True, "tasks": STORE.list_tasks()})

        if path == "/api/record/status":
            return self._send_json({"ok": True, "recording": RECORDING.summary()})

        if path == "/api/run/status":
            return self._send_json({"ok": True, "run": RUN.status()})

        if path == "/api/status":
            sid = None
            status_error = None
            try:
                sid = HUB.get(allow_create=False)
            except AppiumError as exc:
                status_error = exc
            w, h = (HUB.size or (0, 0)) if sid else (0, 0)
            metadata = HUB.describe(sid, w, h)
            payload = {
                "ok": status_error is None,
                "session": (sid[:8] + "…") if sid else None,
                "device": metadata["device"],
                "udid": metadata["device"].get("udid"),
                "connectionType": metadata["device"].get("connectionType"),
                "wda": metadata["wda"],
                "appium": metadata["appium"],
                "automation": metadata["config"],
                "stream": VIDEO.status(),
                "recording": RECORDING.summary(),
                "run": RUN.brief(),
            }
            if status_error is not None:
                payload["error"] = str(status_error)
                payload["code"] = status_error.code
                if ((metadata["wda"].get("ready") or AUTOMATION.auto_start_wda) and AUTOMATION.can_create_wireless
                        and time.time() - HUB.last_auto_attempt >= 10):
                    HUB.last_auto_attempt = time.time()
                    threading.Thread(target=connect_session_async, daemon=True).start()
            return self._send_json(payload, status_error.status if status_error else 200)

        if path == "/api/source":
            try:
                xml = HUB.session_call("/source", timeout=30.0)
                nodes = parse_source(xml)
                return self._send_json({"ok": True, "count": len(nodes), "nodes": nodes})
            except AppiumError as exc:
                return self._send_json(
                    {"ok": False, "error": str(exc), "code": exc.code}, exc.status
                )
            except Exception as exc:
                return self._send_json(
                    {"ok": False, "error": "控件树解析失败：%s" % exc}, 502
                )

        if path.startswith("/api/screenshots/"):
            name = path.rsplit("/", 1)[-1]
            if not re.match(r"^[A-Za-z0-9_.-]+\.png$", name):
                return self._send_json({"ok": False, "error": "非法文件名"}, 400)
            try:
                data = (SCREENSHOT_DIR / name).read_bytes()
            except OSError:
                return self._send_json({"ok": False, "error": "截图不存在"}, 404)
            return self._send_bytes(data, "image/png")

        if path == "/api/screen.png":
            try:
                b64 = HUB.session_call("/screenshot", timeout=30.0)
                data = base64.b64decode(b64)
                return self._send_bytes(data, "image/png")
            except AppiumError as exc:
                return self._send_json(
                    {"ok": False, "error": str(exc), "code": exc.code}, exc.status
                )
            except (ValueError, TypeError):
                return self._send_json({"ok": False, "error": "截图解码失败"}, 502)

        return self._send_json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path
        if not path.startswith("/api/"):
            return self._send_json({"ok": False, "error": "not found"}, 404)
        if not self._guard(query):
            return
        try:
            data = self._json_body()
        except ValueError as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 400)

        seg = self._segments()
        try:
            if path == "/api/tasks":
                if self._reject_if_running():
                    return
                task = STORE.create_task(data.get("name"), data.get("group"), data.get("loopCount"))
                return self._send_json({"ok": True, "task": task})

            if path == "/api/tasks/import-mac":
                if self._reject_if_running():
                    return
                added, skipped = STORE.import_mac()
                return self._send_json({"ok": True, "imported": added, "skipped": skipped})

            if path == "/api/record/start":
                if self._reject_if_running():
                    return
                task_id = data.get("taskId")
                summary = RECORDING.start(task_id)
                return self._send_json({"ok": True, "recording": summary})

            if path == "/api/record/stop":
                summary = RECORDING.stop()
                return self._send_json({"ok": True, "recording": summary})

            if path == "/api/run":
                if self._reject_if_running():
                    return
                if RECORDING.active():
                    return self._send_json(
                        {"ok": False, "error": "正在录制，请先停止录制", "code": "recording"}, 409
                    )
                task_id = data.get("taskId")
                loops = data.get("loopCount")
                if loops is not None:
                    STORE.update_task(task_id, {"loopCount": loops})
                run = RUN.start(task_id, loops)
                return self._send_json({"ok": True, "run": run})

            if path == "/api/run/stop":
                stopped = RUN.stop()
                return self._send_json({"ok": True, "stopped": stopped, "run": RUN.brief()})

            if path in ("/api/element", "/api/app", "/api/doubletap"):
                if self._reject_if_running():
                    return
                if RECORDING.active():
                    return self._send_json({"ok": False, "error": "请先停止网页录制"}, 409)
                if path == "/api/doubletap":
                    fx, fy = self._fraction(data.get("fx")), self._fraction(data.get("fy"))
                    w, h = HUB.rect()
                    HUB.double_tap_point(min(w - 1, round(fx * w)), min(h - 1, round(fy * h)))
                    return self._send_json({"ok": True})
                action = data.get("action")
                if path == "/api/app":
                    scripts = {"launch": "launchApp", "activate": "activateApp",
                               "terminate": "terminateApp", "state": "queryAppState",
                               "current": "activeAppInfo", "keyboard_hide": "hideKeyboard"}
                    if not isinstance(action, str) or action not in scripts:
                        raise ValueError("未知应用操作")
                    args = {}
                    if action not in ("current", "keyboard_hide"):
                        bundle = data.get("bundle_id")
                        if not isinstance(bundle, str) or not re.fullmatch(r"[A-Za-z0-9.-]{1,255}", bundle):
                            raise ValueError("需要有效的 bundle_id")
                        args["bundleId"] = bundle
                    value = HUB.session_call("/execute/sync", "POST",
                                             {"script": "mobile: " + scripts[action], "args": [args]})
                    return self._send_json({"ok": True, "result": value})
                loc = normalize_locator(data)
                if (action not in ("find", "click", "clear", "wait_gone") or not loc["value"]
                        or data.get("strategy") not in LOCATOR_STRATEGIES or loc["strategy"] == "point"):
                    raise ValueError("需要有效的控件操作和定位条件")
                deadline = time.monotonic() + min(20, loc["timeout"])
                while True:
                    element = HUB.find_element(loc)
                    if bool(element) != (action == "wait_gone"):
                        break
                    if time.monotonic() >= deadline:
                        return self._send_json({"ok": True, "matched": False, "found": bool(element)})
                    time.sleep(.25)
                rect = HUB.element_rect(element) if element else None
                if action in ("click", "clear"):
                    if self._reject_if_running():
                        return
                    if action == "click":
                        HUB.click_element(element)
                    else:
                        HUB.session_call("/element/%s/clear" % element, "POST", {})
                return self._send_json({"ok": True, "matched": True, "found": bool(element), "rect": rect})

            if path == "/api/tap":
                if self._reject_if_running():
                    return
                action_at = time.time()
                x, y = HUB.tap_fraction(
                    self._fraction(data.get("fx")), self._fraction(data.get("fy"))
                )
                recorded = RECORDING.record(
                    "click", at=action_at, x=x, y=y,
                    remark="点击 (%d, %d)" % (x, y), **self._rec_extra()
                )
                return self._send_json(
                    self._record_payload({"ok": True, "x": x, "y": y}, recorded)
                )

            if path == "/api/longpress":
                if self._reject_if_running():
                    return
                fi = self._long_duration(data.get("duration"))
                action_at = time.time()
                x, y = HUB.long_press_fraction(
                    self._fraction(data.get("fx")), self._fraction(data.get("fy")), fi
                )
                recorded = RECORDING.record(
                    "long_press", at=action_at, x=x, y=y, pressDuration=fi,
                    remark="长按 (%d, %d) %.1fs" % (x, y, fi), **self._rec_extra()
                )
                return self._send_json(
                    self._record_payload({"ok": True, "x": x, "y": y, "duration": fi}, recorded)
                )

            if path == "/api/swipe":
                if self._reject_if_running():
                    return
                fx1 = self._fraction(data.get("fromFx"))
                fy1 = self._fraction(data.get("fromFy"))
                fx2 = self._fraction(data.get("toFx"))
                fy2 = self._fraction(data.get("toFy"))
                try:
                    duration = float(data.get("duration", 0.5))
                except (TypeError, ValueError):
                    duration = 0.5
                duration = max(0.2, min(3.0, duration))
                action_at = time.time()
                x1, y1, x2, y2 = HUB.swipe_fraction(fx1, fy1, fx2, fy2, duration)
                recorded = RECORDING.record(
                    "swipe", at=action_at,
                    startX=x1, startY=y1, endX=x2, endY=y2, swipeDuration=duration,
                    remark="滑动 (%d,%d) -> (%d,%d)" % (x1, y1, x2, y2),
                    **self._rec_extra()
                )
                return self._send_json(
                    self._record_payload({"ok": True, "coords": [x1, y1, x2, y2]}, recorded)
                )

            if path == "/api/button":
                if self._reject_if_running():
                    return
                name = str(data.get("name") or "")
                if name not in APPLY_BUTTON_EVENT:
                    return self._send_json({"ok": False, "error": "未知按键"}, 400)
                action_at = time.time()
                HUB.press_button(name)
                event_type = APPLY_BUTTON_EVENT[name]
                recorded = RECORDING.record(
                    event_type, at=action_at,
                    remark=EVENT_LABELS.get(event_type, event_type),
                    **self._rec_extra()
                )
                return self._send_json(self._record_payload({"ok": True}, recorded))

            if path == "/api/type":
                if self._reject_if_running():
                    return
                text = data.get("text")
                if not isinstance(text, str) or not text.strip():
                    return self._send_json({"ok": False, "error": "请输入文字"}, 400)
                if len(text) > 500:
                    return self._send_json({"ok": False, "error": "一次最多 500 字"}, 400)
                HUB.session_call("/keys", "POST", {"value": [text]})
                return self._send_json({"ok": True})

            if len(seg) == 4 and seg[0] == "api" and seg[1] == "tasks" and seg[3] == "events":
                if self._reject_if_running():
                    return
                task_id = seg[2]
                event = STORE.append_event(task_id, data)
                if not event:
                    return self._send_json({"ok": False, "error": "任务不存在"}, 404)
                return self._send_json({"ok": True, "event": event})

            if len(seg) == 6 and seg[0] == "api" and seg[1] == "tasks" \
                    and seg[3] == "events" and seg[5] == "run":
                if self._reject_if_running():
                    return
                if RECORDING.active():
                    return self._send_json(
                        {"ok": False, "error": "正在录制，请先停止录制", "code": "recording"}, 409
                    )
                run = RUN.start_single(seg[2], seg[4])
                return self._send_json({"ok": True, "run": run})

            if len(seg) == 6 and seg[0] == "api" and seg[1] == "tasks" \
                    and seg[3] == "events" and seg[5] == "move":
                if self._reject_if_running():
                    return
                direction = str(data.get("direction") or "")
                if direction not in ("up", "down"):
                    return self._send_json({"ok": False, "error": "方向必须是 up/down"}, 400)
                events = STORE.move_event(seg[2], seg[4], direction)
                if events is None:
                    return self._send_json({"ok": False, "error": "任务或步骤不存在"}, 404)
                return self._send_json({"ok": True, "events": events})

            return self._send_json({"ok": False, "error": "not found"}, 404)

        except AppiumError as exc:
            return self._send_json({"ok": False, "error": str(exc), "code": exc.code}, exc.status)
        except KeyError as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 404)
        except (TypeError, ValueError) as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            log("POST %s 失败：%r" % (path, exc))
            return self._send_json(
                {"ok": False, "error": "服务器内部错误：%s" % exc, "code": "internal"}, 500
            )

    def do_PATCH(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path
        if not path.startswith("/api/"):
            return self._send_json({"ok": False, "error": "not found"}, 404)
        if not self._guard(query):
            return
        if self._reject_if_running():
            return
        try:
            data = self._json_body()
        except ValueError as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 400)
        seg = self._segments()
        try:
            if len(seg) == 3 and seg[0] == "api" and seg[1] == "tasks":
                task = STORE.update_task(seg[2], data)
                if not task:
                    return self._send_json({"ok": False, "error": "任务不存在"}, 404)
                return self._send_json({"ok": True, "task": task})
            if len(seg) == 5 and seg[0] == "api" and seg[1] == "tasks" and seg[3] == "events":
                event = STORE.update_event(seg[2], seg[4], data)
                if not event:
                    return self._send_json({"ok": False, "error": "任务或步骤不存在"}, 404)
                return self._send_json({"ok": True, "event": event})
            return self._send_json({"ok": False, "error": "not found"}, 404)
        except Exception as exc:
            log("PATCH %s 失败：%r" % (path, exc))
            return self._send_json({"ok": False, "error": str(exc)}, 500)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path
        if not path.startswith("/api/"):
            return self._send_json({"ok": False, "error": "not found"}, 404)
        if not self._guard(query):
            return
        if self._reject_if_running():
            return
        seg = self._segments()
        if len(seg) == 3 and seg[0] == "api" and seg[1] == "tasks":
            task_id = seg[2]
            if RECORDING.active() and str(RECORDING.summary().get("taskId")) == str(task_id):
                RECORDING.stop()
            ok = STORE.delete_task(task_id)
            if not ok:
                return self._send_json({"ok": False, "error": "任务不存在"}, 404)
            return self._send_json({"ok": True})
        if len(seg) == 5 and seg[0] == "api" and seg[1] == "tasks" and seg[3] == "events":
            ok = STORE.delete_event(seg[2], seg[4])
            if not ok:
                return self._send_json({"ok": False, "error": "任务或步骤不存在"}, 404)
            return self._send_json({"ok": True})
        return self._send_json({"ok": False, "error": "not found"}, 404)

    @staticmethod
    def _fraction(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError("坐标必须是 0~1 的小数")
        if not (0.0 <= number <= 1.0):
            raise ValueError("坐标必须是 0~1 的小数")
        return number

    @staticmethod
    def _long_duration(value):
        try:
            duration = float(value)
        except (TypeError, ValueError):
            duration = 1.0
        return max(0.3, min(5.0, duration))

    def _rec_extra(self):
        # 复用当前会话分辨率；正常情况下 HUB.size 已经在动作里更新，不会多发请求。
        if not HUB.size:
            try:
                HUB.rect()
            except AppiumError:
                return {}
        if HUB.size:
            return {"resolution": "%dx%d" % HUB.size}
        return {}


def main():
    global TOKEN, STORE, RECORDING, RUN
    TOKEN = load_token()
    STORE = TaskStore(TASKS_FILE)
    RECORDING = Recording(STORE)
    RUN = RunManager(HUB, STORE, RECORDING)
    RECORDING.run = RUN

    try:
        server = ThreadingHTTPServer((BIND, PORT), Handler)
    except OSError as exc:
        print("端口 %s 启动失败：%s" % (PORT, exc), file=sys.stderr)
        sys.exit(1)
    server.daemon_threads = True
    url = "http://%s:%s/?t=%s" % (lan_ip(), PORT, TOKEN)
    try:
        URL_FILE.write_text(url + "\n", encoding="utf-8")
    except OSError:
        pass
    if AUTOMATION.pairing_bypass and AUTOMATION.udid:
        threading.Thread(target=proxy_bypass.maintain, args=(AUTOMATION, log), daemon=True).start()
    threading.Thread(target=keepalive, daemon=True).start()
    log("IOStest LAN 控制台已启动，监听 %s:%s，%d 个网页任务" % (BIND, PORT, len(STORE.tasks)))
    cfg = AUTOMATION.describe()
    log(
        "自动化配置：mode=%s udid=%s wda=%s autoStartWDA=%s appium=%s"
        % (cfg["mode"], cfg["targetUdid"] or "-", cfg["wdaUrl"] or "-",
           cfg["autoStartWDA"], cfg["appiumUrl"])
    )
    for warning in cfg.get("errors") or []:
        log("配置提示：%s" % warning)
    log("局域网地址：%s，完整访问链接见 .url" % url.split("?")[0])
    print("=" * 68, flush=True)
    print("Windows 浏览器打开：%s" % url, flush=True)
    print("=" * 68, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("收到 Ctrl+C，退出")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
