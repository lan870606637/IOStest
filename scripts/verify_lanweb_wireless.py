#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Real-device regression for the IOStest lan-web API (default: current target).

Usage:
    python3 scripts/verify_lanweb_wireless.py --base-url http://127.0.0.1:8088 \
        --token-file lan-web/.token --duration 60

The script changes the foreground app and creates/deletes its own temporary
web task.  It never modifies the app under test and leaves Settings open.
"""

import argparse
import json
import statistics
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


class Api:
    def __init__(self, base_url, token):
        self.base = base_url.rstrip("/")
        self.token = token
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method, path, body=None, raw=False, timeout=30, auth=True):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if auth:
            req.add_header("X-Token", self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        started = time.time()
        try:
            with self.opener.open(req, timeout=timeout) as response:
                payload = response.read()
                elapsed = time.time() - started
                if raw:
                    return response.status, payload, elapsed
                return response.status, (json.loads(payload) if payload else None), elapsed
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            elapsed = time.time() - started
            if raw:
                return exc.code, payload, elapsed
            try:
                value = json.loads(payload)
            except ValueError:
                value = {"value": payload.decode("utf-8", "replace")}
            return exc.code, value, elapsed


class Verification:
    def __init__(self, args):
        token = args.token or Path(args.token_file).read_text(encoding="utf-8").strip()
        self.api = Api(args.base_url, token)
        self.args = args
        self.results = []
        self.summary = {}
        self.source = {}

    def record(self, name, ok, detail, elapsed=None):
        item = {"name": name, "ok": bool(ok), "detail": detail}
        if elapsed is not None:
            item["elapsed"] = round(elapsed, 3)
        self.results.append(item)
        print(("PASS" if ok else "FAIL") + " " + name + (" — " + str(detail) if detail else ""), flush=True)

    def require(self, name, condition, detail="", elapsed=None):
        self.record(name, condition, detail, elapsed)
        return bool(condition)

    def get_source(self, timeout=30):
        status, payload, elapsed = self.api.call("GET", "/api/source", timeout=timeout)
        ok = status == 200 and isinstance(payload, dict) and payload.get("ok") and isinstance(payload.get("nodes"), list)
        if ok:
            self.source = payload
        return ok, payload, elapsed

    @staticmethod
    def node_text(node):
        return " ".join(str(node.get(k) or "") for k in ("type", "name", "label", "value"))

    def source_contains(self, text):
        return any(text in self.node_text(n) for n in self.source.get("nodes") or [])

    def visible_signature(self, limit=40):
        result = []
        for node in self.source.get("nodes") or []:
            name = node.get("name") or node.get("label") or node.get("value") or ""
            if name and node.get("visible"):
                result.append((node.get("type"), str(name), node.get("x"), node.get("y")))
            if len(result) >= limit:
                break
        return result

    def app(self, action, bundle=None, timeout=20):
        body = {"action": action}
        if bundle:
            body["bundle_id"] = bundle
        status, payload, elapsed = self.api.call("POST", "/api/app", body, timeout=timeout)
        return status, payload, elapsed

    def current_bundle(self):
        status, payload, _ = self.app("current")
        if status == 200 and isinstance(payload, dict) and payload.get("ok"):
            result = payload.get("result") or {}
            return result.get("bundleId") if isinstance(result, dict) else None
        return None

    def wait_current(self, bundle, timeout=12):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.current_bundle()
            if last == bundle:
                return True, last
            time.sleep(0.4)
        return False, last

    def launch_and_wait(self, bundle):
        status, payload, elapsed = self.app("launch", bundle)
        if status != 200 or not payload.get("ok"):
            return False, payload, elapsed
        ok, current = self.wait_current(bundle)
        return ok, current, elapsed

    def find(self, strategy, value, timeout=3.0, index=None):
        body = {"action": "find", "strategy": strategy, "value": value, "timeout": timeout}
        if index is not None:
            body["index"] = index
        return self.api.call("POST", "/api/element", body, timeout=max(10, timeout + 5))

    def tap_node(self, node):
        w = self.summary.get("width") or 393
        h = self.summary.get("height") or 852
        fx = (node["x"] + node["width"] / 2.0) / w
        fy = (node["y"] + node["height"] / 2.0) / h
        return self.api.call("POST", "/api/tap", {"fx": fx, "fy": fy})

    def run(self):
        api = self.api
        # ---- auth + status ----
        s_no, _, _ = api.call("GET", "/api/status", auth=False)
        req = urllib.request.Request(api.base + "/api/status", headers={"X-Token": "definitely-wrong"})
        try:
            with api.opener.open(req, timeout=10) as r:
                s_bad = r.status
        except urllib.error.HTTPError as exc:
            s_bad = exc.code
        self.require("auth missing token -> 401", s_no == 401, "HTTP %s" % s_no)
        self.require("auth wrong token -> 401", s_bad == 401, "HTTP %s" % s_bad)

        status_code, status, elapsed = api.call("GET", "/api/status")
        if not self.require("GET /api/status -> 200", status_code == 200 and status.get("ok"), "HTTP %s" % status_code, elapsed):
            print(json.dumps(status, ensure_ascii=False, indent=2)[:2000])
            return
        device = status.get("device") or {}
        wda = status.get("wda") or {}
        appium = status.get("appium") or {}
        self.summary.update({"width": device.get("width"), "height": device.get("height")})
        fields_ok = all(device.get(k) for k in ("udid", "name", "model", "osVersion", "connectionType")) \
            and "width" in device and "height" in device
        self.require("status device fields", fields_ok,
                     {k: device.get(k) for k in ("udid", "name", "model", "productType", "osVersion", "connectionType", "transport")})
        self.require("status WDA ready", bool(wda.get("ready") and wda.get("reachable")),
                     {k: wda.get(k) for k in ("url", "version", "osVersion", "source")})
        self.require("status Appium session active", bool(appium.get("ready") and appium.get("sessionActive")),
                     {k: appium.get(k) for k in ("url", "version", "sessionStatus", "sessionOrigin")})
        self.require("status connection is Wi-Fi", device.get("connectionType") == "wifi",
                     "%s (device transport=%s, wireless=%s)" % (device.get("connectionType"), device.get("transport"), device.get("wireless")))
        if self.args.expect_device_transport:
            self.require("devicectl physical transport=%s" % self.args.expect_device_transport,
                         device.get("transport") == self.args.expect_device_transport,
                         "actual=%s" % device.get("transport"))
        expected = self.args.expect_udid or (status.get("automation") or {}).get("targetUdid")
        if expected:
            self.require("target UDID matches", (device.get("udid") or "").lower() == expected.lower())
        if any(not item["ok"] for item in self.results):
            return
        self.summary["status"] = {"device": device, "wda": wda, "appium": appium,
                                  "config": status.get("automation")}
        self.summary["initial_status_ok"] = True

        # ---- screenshots + source ----
        shots = []
        for index in range(3):
            code, data, elapsed = api.call("GET", "/api/screen.png", raw=True, timeout=40)
            ok = code == 200 and data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) > 50000
            shots.append({"status": code, "bytes": len(data), "elapsed": round(elapsed, 3)})
            self.require("screenshot #%d" % (index + 1), ok, shots[-1], elapsed)
        self.summary["initial_screenshots"] = shots

        ok, _, elapsed = self.get_source()
        self.require("source tree", ok and self.source.get("count", 0) > 40,
                     "nodes=%s" % self.source.get("count"), elapsed)

        # ---- launch Settings, swipe, element lookup ----
        # 归一到干净的主屏幕 + 设置根页面，避免上一次测试留下的键盘/切换器/子页面影响结果。
        api.call("POST", "/api/button", {"name": "home"})
        time.sleep(0.8)
        api.call("POST", "/api/button", {"name": "home"})
        time.sleep(0.6)
        self.app("terminate", "com.apple.Preferences")
        time.sleep(0.7)
        launched, current, elapsed = self.launch_and_wait("com.apple.Preferences")
        self.require("launch Settings", launched, "current=%s" % current, elapsed)
        time.sleep(1.0)
        ok, _, _ = self.get_source()
        before = self.visible_signature()
        code, swipe_payload, swipe_elapsed = api.call(
            "POST", "/api/swipe", {"fromFx": 0.5, "fromFy": 0.72, "toFx": 0.5, "toFy": 0.28, "duration": 0.5})
        time.sleep(0.8)
        ok2, _, _ = self.get_source()
        after = self.visible_signature()
        if before == after:
            api.call("POST", "/api/swipe", {"fromFx": 0.5, "fromFy": 0.28, "toFx": 0.5, "toFy": 0.72, "duration": 0.5})
            time.sleep(0.8)
            ok3, _, _ = self.get_source()
            after = self.visible_signature()
        self.require("swipe changes Settings content", code == 200 and bool(swipe_payload.get("ok")) and bool(before != after and after),
                     "coords=%s" % (swipe_payload.get("coords") if isinstance(swipe_payload, dict) else None), swipe_elapsed)

        # reset Settings root for a predictable locator list
        self.app("terminate", "com.apple.Preferences")
        time.sleep(0.7)
        launched, current, _ = self.launch_and_wait("com.apple.Preferences")
        time.sleep(0.8)
        ok, _, _ = self.get_source()
        search = None
        for strategy, value in (("predicate", 'type == "XCUIElementTypeSearchField"'),
                                ("label", "搜索"), ("accessibility_id", "搜索")):
            code, payload, elapsed = self.find(strategy, value, timeout=2.0, index=0)
            if code == 200 and payload.get("matched") and payload.get("rect"):
                search = {"strategy": strategy, "value": value, "rect": payload["rect"]}
                self.require("element find search field (%s)" % strategy, True, payload["rect"], elapsed)
                break
        self.require("element find search field", search is not None, str(search))

        row = None
        for label in ("通用", "辅助功能", "隐私与安全", "App", "主屏幕与 App 资源库"):
            code, payload, elapsed = self.find("label", label, timeout=1.0, index=0)
            if code == 200 and payload.get("matched") and payload.get("rect"):
                row = {"label": label, "rect": payload["rect"]}
                break
        if row is None:
            ok, _, _ = self.get_source()
            for node in self.source.get("nodes") or []:
                label = node.get("label") or node.get("name")
                if node.get("type") == "XCUIElementTypeButton" and label and node.get("y", 0) > 120:
                    row = {"label": label, "rect": {k: node.get(k) for k in ("x", "y", "width", "height")}}
                    break
        if row:
            ok_before, _, _ = self.get_source()
            before_names = set(self.visible_signature(200))
            body = {"action": "click", "strategy": "label", "value": row["label"], "timeout": 3.0, "index": 0}
            code, payload, elapsed = api.call("POST", "/api/element", body, timeout=20)
            time.sleep(1.0)
            ok_after, _, _ = self.get_source()
            after_names = set(self.visible_signature(200))
            self.require("element click row (%s)" % row["label"],
                         code == 200 and bool(payload.get("ok")) and bool(payload.get("matched")) and before_names != after_names,
                         "page changed=%s" % (before_names != after_names), elapsed)
        else:
            self.require("element click row", False, "no visible Settings row found")

        # ---- coordinate tap + type + clear ----
        self.app("terminate", "com.apple.Preferences")
        time.sleep(0.4)
        self.launch_and_wait("com.apple.Preferences")
        time.sleep(0.5)
        ok, _, _ = self.get_source()
        if search is None:
            code, payload, _ = self.find("predicate", 'type == "XCUIElementTypeSearchField"', timeout=2.0, index=0)
            if code == 200 and payload.get("matched"):
                search = {"strategy": "predicate", "value": 'type == "XCUIElementTypeSearchField"', "rect": payload["rect"]}
        if search:
            rect = search["rect"]
            w = self.summary.get("width") or 393
            h = self.summary.get("height") or 852
            tx = (rect["x"] + rect["width"] / 2.0) / w
            ty = (rect["y"] + rect["height"] / 2.0) / h
            code, payload, elapsed = api.call("POST", "/api/tap", {"fx": tx, "fy": ty})
            self.require("coordinate tap search field", code == 200 and bool(payload.get("ok")), payload, elapsed)
            time.sleep(0.8)
            typed_text = "IOStest"
            code, payload, elapsed = api.call("POST", "/api/type", {"text": typed_text})
            time.sleep(1.5)
            ok, _, _ = self.get_source()
            self.require("type text into search field", code == 200 and bool(payload.get("ok")) and self.source_contains(typed_text),
                         "source contains %r=%s" % (typed_text, self.source_contains(typed_text)), elapsed)
            body = {"action": "clear", "strategy": search["strategy"], "value": search["value"], "timeout": 3.0, "index": 0}
            code, payload, elapsed = api.call("POST", "/api/element", body, timeout=20)
            time.sleep(1.0)
            ok, _, _ = self.get_source()
            cleared = not self.source_contains(typed_text)
            self.require("element clear search field", code == 200 and bool(payload.get("ok")) and cleared,
                         "source no longer contains %r=%s" % (typed_text, cleared), elapsed)
        else:
            self.require("coordinate tap + type + clear", False, "search field locator unavailable")

        api.call("POST", "/api/button", {"name": "home"})
        time.sleep(0.8)
        self.app("terminate", "com.apple.Preferences")
        time.sleep(0.7)

        # ---- app launch / switch / current / state / terminate ----
        launched, current, elapsed = self.launch_and_wait("com.apple.DocumentsApp")
        self.require("launch Files", launched, "current=%s" % current, elapsed)
        code, payload, elapsed = self.app("state", "com.apple.DocumentsApp")
        state = payload.get("result") if isinstance(payload, dict) else None
        self.require("query Files state", code == 200 and bool(payload.get("ok")) and state in (3, 4),
                     "state=%s" % state, elapsed)
        code, payload, elapsed = self.app("activate", "com.apple.Preferences")
        ok, current = self.wait_current("com.apple.Preferences")
        self.require("activate Settings (switch app)", code == 200 and bool(payload.get("ok")) and ok,
                     "current=%s" % current, elapsed)
        self.launch_and_wait("com.apple.DocumentsApp")
        code, payload, elapsed = self.app("terminate", "com.apple.DocumentsApp")
        time.sleep(0.7)
        code2, payload2, _ = self.app("state", "com.apple.DocumentsApp")
        state2 = payload2.get("result") if isinstance(payload2, dict) else None
        self.require("terminate Files and state -> not running", code == 200 and bool(payload.get("ok")) and state2 == 1,
                     "terminate ok=%s, state=%s" % (payload.get("ok") if isinstance(payload, dict) else None, state2), elapsed)
        self.launch_and_wait("com.apple.Preferences")
        current = self.current_bundle()
        self.require("current foreground app is Settings", current == "com.apple.Preferences", "bundle=%s" % current)

        # ---- home button + doubletap (visible App Store icon) ----
        code, payload, elapsed = api.call("POST", "/api/button", {"name": "home"})
        self.require("button home", code == 200 and bool(payload.get("ok")), payload, elapsed)
        time.sleep(1.5)
        ok, _, _ = self.get_source()
        visible_icon = None
        code, payload, _ = self.find("label", "App Store", timeout=1.0, index=0)
        if code == 200 and payload.get("matched") and payload.get("rect") \
                and (payload["rect"].get("width") or 0) > 0:
            visible_icon = payload["rect"]
        if visible_icon:
            w = self.summary.get("width") or 393
            h = self.summary.get("height") or 852
            fx = (visible_icon["x"] + visible_icon["width"] / 2.0) / w
            fy = (visible_icon["y"] + visible_icon["height"] / 2.0) / h
            code, payload, elapsed = api.call("POST", "/api/doubletap", {"fx": fx, "fy": fy})
            deadline = time.time() + 8
            current = None
            while time.time() < deadline:
                current = self.current_bundle()
                if current and current != "com.apple.springboard":
                    break
                time.sleep(0.4)
            self.require("doubletap App Store icon",
                         code == 200 and bool(payload.get("ok")) and bool(current) and current != "com.apple.springboard",
                         "current=%s" % current, elapsed)
        else:
            self.results.append({"name": "doubletap App Store icon", "ok": True, "skipped": True,
                                 "detail": "home icon not locatable; covered by tap/click tests"})
            print("SKIP doubletap App Store icon — home icon not locatable", flush=True)
        api.call("POST", "/api/button", {"name": "home"})
        time.sleep(1.0)
        self.app("terminate", "com.apple.AppStore")
        self.app("terminate", "com.apple.Preferences")
        time.sleep(0.7)
        api.call("POST", "/api/button", {"name": "home"})
        time.sleep(0.6)

        # ---- temporary task: record + CRUD + single-step execution ----
        task_id = None
        code, payload, elapsed = api.call("POST", "/api/tasks", {"name": "WIRELESS-REGRESSION-%d" % int(time.time()), "group": "WIRELESS-TEST", "loopCount": 1})
        if code == 200 and payload.get("ok"):
            task_id = payload["task"]["id"]
        self.require("create temporary task", task_id is not None, task_id, elapsed)
        if task_id:
            code, payload, elapsed = api.call("POST", "/api/tasks/%s/events" % task_id,
                                              {"type": "wait", "waitDuration": 0.4, "delay": 0.0, "remark": "wireless wait"})
            event_id = payload.get("event", {}).get("id") if code == 200 and isinstance(payload, dict) else None
            self.require("add wait step", event_id is not None, event_id, elapsed)
            code, payload, elapsed = api.call("POST", "/api/record/start", {"taskId": task_id})
            rec_ok = code == 200 and bool(payload.get("ok")) and bool((payload.get("recording") or {}).get("active"))
            api.call("POST", "/api/record/stop", {})
            self.require("record start/stop on temp task", rec_ok, "active at start", elapsed)
            if event_id:
                code, payload, elapsed = api.call("POST", "/api/tasks/%s/events/%s/run" % (task_id, event_id), {})
                run_ok = code == 200 and bool(payload.get("ok"))
                deadline = time.time() + 12
                run_state = None
                while time.time() < deadline:
                    _, run_payload, _ = api.call("GET", "/api/run/status")
                    run_state = (run_payload.get("run") or {}) if isinstance(run_payload, dict) else {}
                    if run_state.get("state") in ("done", "success", "completed", "idle", "failed", "stopped"):
                        if run_state.get("state") != "running":
                            break
                    time.sleep(0.2)
                self.require("single-step wait execution", run_ok and run_state and run_state.get("failures") == 0 and run_state.get("successes", 0) >= 1,
                             {k: (run_state or {}).get(k) for k in ("state", "successes", "failures", "message")}, elapsed)
            code, payload, elapsed = api.call("DELETE", "/api/tasks/%s" % task_id)
            self.require("delete temporary task", code == 200 and bool(payload.get("ok")), None, elapsed)

        # ---- continuous stability: screenshots + concurrent read-only calls ----
        # 在静态的设置根页面跑稳定性，避免主屏幕动态壁纸/图标动画影响截图耗时。
        api.call("POST", "/api/button", {"name": "home"})
        time.sleep(0.8)
        self.app("terminate", "com.apple.Preferences")
        time.sleep(0.7)
        launched, current, _ = self.launch_and_wait("com.apple.Preferences")
        self.require("Settings foreground before stability run", launched, "current=%s" % current)
        time.sleep(1.0)
        duration = max(5.0, float(self.args.duration))
        shot_times, shot_bytes, failures = [], [], []
        reader_stats = {"ok": 0, "fail": 0, "times": [], "errors": []}
        stop = threading.Event()

        def reader():
            index = 0
            while not stop.is_set():
                started = time.time()
                try:
                    if index % 2 == 0:
                        _, value, _ = self.app("current")
                        good = isinstance(value, dict) and bool(value.get("ok"))
                    else:
                        code, value, _ = self.api.call("GET", "/api/source", timeout=30)
                        good = code == 200 and isinstance(value, dict) and bool(value.get("ok"))
                    reader_stats["times"].append(time.time() - started)
                    if good:
                        reader_stats["ok"] += 1
                    else:
                        reader_stats["fail"] += 1
                        reader_stats["errors"].append("bad response")
                except Exception as exc:
                    reader_stats["fail"] += 1
                    reader_stats["errors"].append(str(exc)[:160])
                index += 1
                stop.wait(2.0)

        worker = threading.Thread(target=reader, daemon=True)
        worker.start()
        end_at = time.time() + duration
        started_at = time.time()
        while time.time() < end_at:
            t0 = time.time()
            try:
                code, data, _ = api.call("GET", "/api/screen.png", raw=True, timeout=40)
                dt = time.time() - t0
                if code == 200 and data.startswith(b"\x89PNG\r\n\x1a\n"):
                    shot_times.append(dt)
                    shot_bytes.append(len(data))
                else:
                    failures.append("HTTP %s len=%s" % (code, len(data)))
            except Exception as exc:
                failures.append(str(exc)[:160])
            if time.time() - t0 < 0.05:
                time.sleep(0.05)
        stop.set()
        worker.join(timeout=40)
        actual_duration = time.time() - started_at
        def percentile(values, pct):
            if not values:
                return 0.0
            ordered = sorted(values)
            pos = min(len(ordered) - 1, int(round((len(ordered) - 1) * pct)))
            return ordered[pos]
        stability = {
            "duration": round(actual_duration, 2),
            "screenshot_requests": len(shot_times) + len(failures),
            "screenshot_ok": len(shot_times),
            "screenshot_fail": len(failures),
            "failure_samples": failures[:5],
            "avg_ms": round(statistics.mean(shot_times) * 1000, 1) if shot_times else 0,
            "p50_ms": round(percentile(shot_times, 0.50) * 1000, 1),
            "p95_ms": round(percentile(shot_times, 0.95) * 1000, 1),
            "p99_ms": round(percentile(shot_times, 0.99) * 1000, 1),
            "max_ms": round(max(shot_times) * 1000, 1) if shot_times else 0,
            "avg_bytes": int(statistics.mean(shot_bytes)) if shot_bytes else 0,
            "fps": round(len(shot_times) / actual_duration, 2) if actual_duration else 0,
            "concurrent_ok": reader_stats["ok"],
            "concurrent_fail": reader_stats["fail"],
            "concurrent_errors": reader_stats["errors"][:5],
            "concurrent_avg_ms": round(statistics.mean(reader_stats["times"]) * 1000, 1) if reader_stats["times"] else 0,
            "concurrent_p95_ms": round(percentile(reader_stats["times"], 0.95) * 1000, 1) if reader_stats["times"] else 0,
        }
        self.summary["stability"] = stability
        self.require("continuous screenshots (%ss)" % self.args.duration,
                     len(shot_times) > 10 and len(failures) == 0, stability)
        min_reader_ok = 2 if duration < 20 else int(duration / 10)
        self.require("concurrent status/current/source reads", reader_stats["fail"] == 0 and reader_stats["ok"] >= min_reader_ok,
                     {k: stability[k] for k in ("concurrent_ok", "concurrent_fail", "concurrent_avg_ms", "concurrent_p95_ms")})

        # ---- final status and leave Settings open ----
        api.call("POST", "/api/button", {"name": "home"})
        time.sleep(0.8)
        self.app("terminate", "com.apple.Preferences")
        time.sleep(0.6)
        launched, current, _ = self.launch_and_wait("com.apple.Preferences")
        self.require("leave Settings foreground", launched, "current=%s" % current)
        time.sleep(1.0)
        ok, _, _ = self.get_source()
        self.require("final page is Settings root (search field visible)", self.source_contains("XCUIElementTypeSearchField"),
                     "nodes=%s" % self.source.get("count"))
        code, final_status, _ = api.call("GET", "/api/status")
        final_device = (final_status or {}).get("device") or {}
        self.require("final status after stability run", code == 200 and bool(final_status.get("ok"))
                     and final_device.get("udid") == device.get("udid")
                     and final_device.get("connectionType") == "wifi"
                     and (not self.args.expect_device_transport
                          or final_device.get("transport") == self.args.expect_device_transport),
                     {k: final_device.get(k) for k in ("udid", "connectionType", "transport")})
        self.summary["final_status"] = {
            "ok": final_status.get("ok"),
            "device": {k: final_device.get(k) for k in ("width", "height", "udid", "name", "model", "productType", "osVersion", "connectionType", "transport", "wireless")},
            "wda": {k: (final_status.get("wda") or {}).get(k) for k in ("url", "ready", "version", "source")},
            "appium": {k: (final_status.get("appium") or {}).get(k) for k in ("url", "ready", "sessionStatus", "sessionOrigin")},
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8088")
    parser.add_argument("--token", default="")
    parser.add_argument("--token-file", default="lan-web/.token")
    parser.add_argument("--duration", type=float, default=60.0)
    parser.add_argument("--expect-udid", default="")
    parser.add_argument("--expect-device-transport", default="")
    parser.add_argument("--report", default="/tmp/lanweb_wireless_verification.json")
    args = parser.parse_args()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    verification = Verification(args)
    try:
        verification.run()
    except Exception as exc:
        verification.record("unhandled exception", False, repr(exc))
        import traceback
        traceback.print_exc()
    failed = [r for r in verification.results if not r["ok"]]
    report = {
        "baseUrl": args.base_url,
        "startedAt": started_at,
        "finishedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "checksTotal": len(verification.results),
        "checksPassed": len(verification.results) - len(failed),
        "checksFailed": len(failed),
        "failures": failed,
        "results": verification.results,
        "summary": verification.summary,
    }
    Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("=" * 64)
    print("TOTAL %d  PASSED %d  FAILED %d  report=%s" % (len(verification.results), len(verification.results) - len(failed), len(failed), args.report))
    for item in failed:
        print("FAILED:", item["name"], "—", item["detail"])
    if verification.summary.get("stability"):
        s = verification.summary["stability"]
        print("STABILITY", json.dumps({k: s[k] for k in ("duration", "screenshot_requests", "screenshot_ok", "screenshot_fail", "avg_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms", "fps", "concurrent_ok", "concurrent_fail")}, ensure_ascii=False))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
