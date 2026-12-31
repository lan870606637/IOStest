import unittest
from unittest.mock import patch

import proxy_bypass as pb


class PairingProxyTests(unittest.TestCase):
    enabled = "Enabled: Yes\nServer: 127.0.0.1\nPort: 7890"
    addresses = ["fe80::ab%en1", "fd00::12"]

    @patch("proxy_bypass.networksetup")
    def test_off_or_other_proxy(self, run):
        for value in ("Enabled: No", self.enabled.replace("7890", "8080"),
                      self.enabled.replace("127.0.0.1", "192.168.1.1")):
            run.return_value = value
            self.assertFalse(pb.repair("Wi-Fi", self.addresses, 7890))
        self.assertEqual(run.call_count, 3)

    @patch("proxy_bypass.networksetup")
    def test_preserve_repair_and_repeat(self, run):
        old = "*.local\n192.168.*\nfe80::ab%en1"
        new = old + "\nfd00::12"
        run.side_effect = [self.enabled, old, "", new, self.enabled, new]
        self.assertTrue(pb.repair("Ethernet", self.addresses, 7890))
        run.assert_any_call("-setproxybypassdomains", "Ethernet", *new.splitlines())
        self.assertFalse(pb.repair("Ethernet", self.addresses, 7890))

    def test_reject_nonlocal(self):
        for address in ("*", "::", "2001:db8::1", "fd00::/8", "fe80::1%*"):
            with self.assertRaises(ValueError):
                pb.local_addresses([address])

    @patch("proxy_bypass.networksetup")
    def test_roam_preserves_user_exceptions(self, run):
        owned = {"Wi-Fi": ["fe80::ab%en1", "fd00::12"]}
        old = "*.local\nfd00::1\nfe80::ab%en1\nfd00::12"
        new = "*.local\nfd00::1\nfd11::2"
        run.side_effect = [self.enabled, old, "", new]
        self.assertTrue(pb.repair("Wi-Fi", ["fd00::1", "fd11::2"], 7890, owned))
        self.assertEqual(owned["Wi-Fi"], ["fd11::2"])
        run.assert_any_call("-setproxybypassdomains", "Wi-Fi", *new.splitlines())

    @patch("proxy_bypass.subprocess.check_output")
    @patch("proxy_bypass.socket.if_indextoname", return_value="en1")
    @patch("proxy_bypass.socket.getaddrinfo")
    def test_dynamic_addresses_and_ambiguity(self, resolve, interface, ndp):
        host = "phone.coredevice.local"
        record = {"pairingState": "paired", "localHostnames": [host]}
        resolve.return_value = [(None, ("fe80::7", 0, 0, 12)), (None, ("fd00::5", 0, 0, 0)),
                                (None, ("2001:db8::1", 0, 0, 0))]
        ndp.return_value = "fe80::7%en1 1:2:3:4:5:6 en1\nfd00::5 1:2:3:4:5:6 en1"
        self.assertEqual(pb.discover(record, host), ["fd00::5", "fe80::7", "fe80::7%en1"])
        ndp.return_value = ndp.return_value.replace("fd00::5 1:", "fd00::5 9:")
        self.assertFalse(pb.discover(record, host))
        self.assertFalse(pb.discover(record, "other.coredevice.local"))
        self.assertFalse(pb.discover(dict(record, pairingState="unpaired"), host))
