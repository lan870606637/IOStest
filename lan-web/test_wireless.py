#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import tempfile
import threading
import unittest
from unittest.mock import patch
import concurrent.futures
import uuid

import server
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import wireless


class WirelessConfigTests(unittest.TestCase):
    def make_config(self, web, app, env=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "ios_config.json").write_text(json.dumps(web), encoding="utf-8")
        app_path = root / "app_config.json"
        app_path.write_text(json.dumps(app), encoding="utf-8")
        merged_env = {"IOS_APP_CONFIG": str(app_path)}
        merged_env.update(env or {})
        return wireless.AutomationConfig.load(env=merged_env, root=root)

    def test_config_precedence_and_url_parsing(self):
        config = self.make_config(
            {
                "connectionMode": "wifi",
                "udid": "WEB-UDID",
                "wdaHost": "http://192.168.8.120:8101/status",
                "wdaPort": 8100,
                "autoStartWDA": False,
            },
            {
                "automationConnectionMode": "usb",
                "wirelessDeviceUDID": "APP-UDID",
                "wdaHost": "app-host.local",
                "developerTeamID": "TEAM123456",
            },
        )
        self.assertEqual(config.mode, "wifi")
        self.assertEqual(config.udid, "WEB-UDID")
        self.assertEqual(config.wda_host, "192.168.8.120")
        self.assertEqual(config.wda_port, 8100)
        self.assertFalse(config.auto_start_wda)
        self.assertEqual(config.team_id, "TEAM123456")
        self.assertFalse(config.describe()["autoStartWDA"])

    def test_env_overrides_and_fallback_to_mac_app(self):
        config = self.make_config(
            {}, {"automationConnectionMode": "wifi", "wirelessDeviceUDID": "APP-UDID",
                 "wdaHost": "app-host.local", "wdaPort": 8102},
            env={"IOS_UDID": "ENV-UDID", "IOS_WDA_HOST": "http://env-host.local:8103",
                 "IOS_CONNECTION_MODE": "auto"},
        )
        self.assertEqual(config.mode, "auto")
        self.assertEqual(config.udid, "ENV-UDID")
        self.assertEqual(config.wda_host, "env-host.local")
        self.assertEqual(config.wda_port, 8102)  # explicit wdaPort in app config wins

    def test_candidate_urls_include_coredevice_and_mdns_fallbacks(self):
        config = self.make_config(
            {"connectionMode": "wifi", "udid": "U1", "wdaHost": "192.168.99.111"},
            {},
        )
        record = {
            "name": "iPhone15",
            "localHostnames": ["iPhone15.coredevice.local", "192.168.99.111"],
            "potentialHostnames": ["00008120.coredevice.local"],
        }
        urls = config.candidate_wda_urls(record)
        self.assertEqual(urls[0], "http://192.168.99.111:8100")
        self.assertIn("http://iphone15.coredevice.local:8100", urls)
        self.assertIn("http://iphone15.local:8100", urls)
        self.assertEqual(len(urls), len(set(urls)))

    def test_wireless_creation_requires_target_udid(self):
        config = self.make_config({"connectionMode": "wifi", "wdaHost": "iphone15.local"}, {})
        self.assertFalse(config.can_create_wireless)
        config.udid = "U1"
        self.assertTrue(config.can_create_wireless)


class WirelessProtocolTests(unittest.TestCase):
    def test_normalize_new_devicectl_schema(self):
        record = {
            "identifier": "CORE-ID",
            "properties": {
                "hardware": {"udid": "U1", "marketingName": "iPhone 15", "productType": "iPhone15,4",
                             "fidelity": "physical"},
                "state": {"name": "目标手机"},
                "connection": {"transportType": "localNetwork", "state": "connected",
                               "pairingState": "paired", "potentialHostnames": ["phone.coredevice.local"]},
                "software": {"osVersionNumber": {"stringValue": "27.3"}},
            },
        }
        device = wireless.normalize_device_record(record)
        self.assertEqual(device["udid"], "U1")
        self.assertEqual(device["name"], "目标手机")
        self.assertEqual(device["model"], "iPhone 15")
        self.assertEqual(device["productType"], "iPhone15,4")
        self.assertEqual(device["osVersion"], "27.3")
        self.assertEqual(device["transportType"], "localNetwork")
        self.assertEqual(device["tunnelState"], "connected")
        self.assertEqual(device["localHostnames"], ["phone.coredevice.local"])

    def test_probe_uses_only_matching_paired_tunnel(self):
        record = {"localHostnames": ["Phone.coredevice.local"], "tunnelIPAddress": "fd00::1",
                  "tunnelState": "connected", "pairingState": "paired"}
        target = "http://phone.coredevice.local:8101"
        self.assertEqual(wireless.probe_url(target, record), "http://[fd00::1]:8101")
        other = "http://other.coredevice.local:8101"
        self.assertEqual(wireless.probe_url(other, record), other)
        self.assertEqual(wireless.probe_url(target, dict(record, tunnelState="disconnected")), target)

    def test_simulators_are_ignored(self):
        record = {"hardwareProperties": {"udid": "SIM", "reality": "simulated"},
                  "deviceProperties": {"name": "iPhone 17"}}
        self.assertIsNone(wireless.normalize_device_record(record))

    def test_session_matching_and_connection_classification(self):
        self.assertTrue(wireless.session_matches_target({"udid": "abc"}, "ABC"))
        self.assertFalse(wireless.session_matches_target({"udid": "other"}, "ABC"))
        self.assertFalse(wireless.session_matches_target({}, "ABC"))
        self.assertTrue(wireless.session_matches_target({}, ""))
        self.assertEqual(
            wireless.classify_connection({"udid": "U1", "webDriverAgentUrl": "http://phone.local:8100"},
                                         {"transportType": "wired"}),
            "wifi",
        )
        self.assertEqual(wireless.classify_connection({"udid": "U1"}, {"transportType": "wired"}), "usb")
        self.assertEqual(wireless.classify_connection({}, {"transportType": "localNetwork"}), "wifi")

    def test_wireless_capabilities(self):
        config = wireless.AutomationConfig()
        config.mode = "wifi"
        config.udid = "U1"
        config.wda_host = "phone.local"
        config.wda_port = 8101
        caps = wireless.build_wireless_capabilities(config, "U1", "27.3", "http://phone.local:8101")
        self.assertEqual(caps["platformName"], "iOS")
        self.assertEqual(caps["appium:automationName"], "XCUITest")
        self.assertEqual(caps["appium:udid"], "U1")
        self.assertEqual(caps["appium:webDriverAgentUrl"], "http://phone.local:8101")
        self.assertEqual(caps["appium:wdaRemotePort"], 8101)
        self.assertEqual(caps["appium:platformVersion"], "27.3")
        self.assertTrue(caps["appium:noReset"])
        self.assertEqual(caps["appium:newCommandTimeout"], 600)

    def test_split_host_port_variants(self):
        self.assertEqual(wireless.split_host_port("192.168.8.120", 8100), ("192.168.8.120", 8100))
        self.assertEqual(wireless.split_host_port("192.168.8.120:8105", 8100), ("192.168.8.120", 8105))
        self.assertEqual(wireless.split_host_port("http://phone.local:8106/status", 8100), ("phone.local", 8106))
        self.assertEqual(wireless.split_host_port("http://[fe80::1]:8107", 8100), ("fe80::1", 8107))
        self.assertEqual(wireless.wda_base_url("fe80::1", 8100), "http://[fe80::1]:8100")

    def test_wda_status_parses_ready_payload(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"value": {"ready": True, "state": "success",
                                             "build": {"version": "16.17.6"},
                                             "os": {"version": "27.3"},
                                             "ios": {"ip": "192.168.99.111"}}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        status = wireless.wda_status("http://127.0.0.1:%d" % server.server_port)
        self.assertTrue(status["ready"])
        self.assertEqual(status["version"], "16.17.6")
        self.assertEqual(status["osVersion"], "27.3")
        self.assertEqual(status["iosIP"], "192.168.99.111")


class InstalledRunnerTests(unittest.TestCase):
    def setUp(self):
        self.cfg = wireless.AutomationConfig()
        self.cfg.udid = "U1"
        self.cfg.installed_runner = "com.example.wda.xctrunner"
        self.cfg.wda_host = "phone.coredevice.local"
        self.launcher = wireless.WDALauncher(self.cfg)
        self.record = dict(udid="U1", pairingState="paired", tunnelState="connected",
                           tunnelIPAddress="fd00::1", localHostnames=[self.cfg.wda_host])

    @patch("wireless.subprocess.run")
    def test_reject_other_phone_or_untrusted_tunnel(self, run):
        for override in (dict(udid="U2"), dict(pairingState="unpaired"),
                         dict(tunnelState="unavailable"), dict(localHostnames=["other.local"])):
            self.assertIsNone(self.launcher._launch_installed("U1", dict(self.record, **override)))
        run.assert_not_called()

    @patch("wireless.wda_status", return_value={"ready": True})
    @patch("wireless.subprocess.run")
    def test_probe_tunnel_keep_shared_hostname(self, run, probe):
        url, state = self.launcher._launch_installed("U1", self.record)
        self.assertEqual(url, "http://phone.coredevice.local:8100")
        self.assertEqual(state["url"], url)
        probe.assert_called_once_with("http://[fd00::1]:8100", timeout=1)
        args = run.call_args[0][0]
        self.assertEqual(args[args.index("--device") + 1], "U1")
        self.assertEqual(args[-1], self.cfg.installed_runner)

    @patch("wireless.subprocess.run", side_effect=OSError())
    def test_missing_runner_falls_back(self, run):
        self.assertIsNone(self.launcher._launch_installed("U1", self.record))
        run.assert_called_once()


class SharedSessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.config = wireless.AutomationConfig()
        self.config.mode = "wifi"
        self.config.udid = "U1"
        self.config.wda_host = "phone.local"
        self.sid = str(uuid.uuid4())
        self.caps = {"udid": "U1", "webDriverAgentUrl": "http://phone.local:8100"}
        paths = patch.multiple(server, LOG_FILE=root / "test.log", SHARED_DIR=root, SHARED_SESSION=root / "wireless-session.id",
                               LAST_SESSION_FILE=root / "last", AUTOMATION=self.config,
                               APPIUM_LOG=root / "app", AUTO_APPIUM_LOG=root / "web")
        paths.start()
        self.addCleanup(paths.stop)

    def test_tunnel_pending_does_not_start_xcodebuild(self):
        self.config.installed_runner = "com.example.wda.xctrunner"
        hub = server.Hub()
        record = dict(udid="U1", pairingState="paired", tunnelState="disconnected")
        with patch.object(server, "ensure_appium_running"), patch("server.subprocess.run") as activate, \
             patch.object(hub, "_device_record", return_value=record), \
             patch.object(hub.wda_launcher, "ensure_started") as launch:
            with self.assertRaises(server.AppiumError) as error:
                hub._create_wireless_session()
            self.assertEqual(error.exception.code, "tunnel_pending")
            activate.assert_called_once()
            launch.assert_not_called()

    def test_local_address_ignores_virtual_tunnel(self):
        nwi = "utun4 : flags\n address : 198.18.0.1\n en1 : flags\n address : 192.168.1.57\n"
        with patch("server.subprocess.check_output", return_value=nwi):
            self.assertEqual(server.lan_ip(), "192.168.1.57")

    def test_concurrent_discovery_creates_only_once(self):
        hubs = [server.Hub(), server.Hub()]
        with patch.object(server.Hub, "_create_wireless_session",
                          return_value=(self.sid, (393, 852), self.caps)) as create, \
             patch.object(server.Hub, "_session_capabilities", return_value=self.caps), \
             patch.object(server.Hub, "_validate", return_value=(393, 852)), \
             concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(lambda hub: hub.discover(), hubs)), [self.sid] * 2)
            create.assert_called_once()
            self.assertEqual(server.shared_candidate(), self.sid)

    def test_reject_wrong_device_host_and_transport(self):
        hub = server.Hub()
        for caps in (dict(self.caps, udid="U2"), {"udid": "U1"},
                     dict(self.caps, webDriverAgentUrl="http://other.local:8100")):
            hub._caps_cache[self.sid] = caps
            with patch.object(hub, "_validate") as validate:
                self.assertIsNone(hub._usable_session(self.sid))
                validate.assert_not_called()
        self.config.mode = "usb"
        hub._caps_cache[self.sid] = self.caps
        self.assertIsNone(hub._usable_session(self.sid))

    def test_healthy_appium_is_not_restarted(self):
        hub = server.Hub()
        with patch.object(server, "ensure_appium_running") as ensure, \
             patch.object(hub, "_device_record", return_value={}), \
             patch.object(server, "find_ready_wda", return_value=(self.caps["webDriverAgentUrl"], {}, [])), \
             patch.object(server, "appium_http", return_value=(200, {"value": {"sessionId": self.sid}})), \
             patch.object(hub, "_validate", return_value=(393, 852)):
            self.assertEqual(hub._create_wireless_session()[0], self.sid)
            ensure.assert_called_once_with(self.config, server.log)

    def test_offline_phone_does_not_launch_xcodebuild(self):
        hub = server.Hub()
        with patch.object(server, "ensure_appium_running"), \
             patch.object(hub, "_device_record", return_value={"tunnelState": "unavailable"}), \
             patch.object(server, "find_ready_wda", return_value=(None, {}, [])), \
             patch.object(hub.wda_launcher, "ensure_started") as launch:
            with self.assertRaises(server.AppiumError) as error:
                hub._create_wireless_session()
            self.assertEqual(error.exception.code, "device_offline")
            launch.assert_not_called()

    def test_timeout_never_replays_tap(self):
        hub = server.Hub()
        with patch.object(hub, "get", return_value=self.sid), \
             patch.object(server, "appium_http", side_effect=server.AppiumError("timeout", "appium_timeout")) as call, \
             patch.object(server.threading, "Thread") as thread:
            with self.assertRaises(server.AppiumError):
                hub.session_call("/execute/sync", "POST", {"script": "mobile: tap"})
            call.assert_called_once()
            thread.return_value.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
