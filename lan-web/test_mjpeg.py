import http.client
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
import unittest
from unittest.mock import patch

import mjpeg
import server
import wireless


class Camera(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=--BoundaryString")
        self.end_headers()
        self.server.count += 1
        n = self.server.count
        while not self.server.stop.is_set():
            frame = b"\xff\xd8" + str(n).encode() + b"\xff\xd9"
            try:
                self.wfile.write(b"--BoundaryString\r\nContent-type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame) + frame + b"\r\n")
            except OSError:
                return
            if n == 1 and self.server.disconnect.is_set():
                return
            time.sleep(.02)

    def log_message(self, *args):
        pass


class RelayTests(unittest.TestCase):
    def listen(self, handler):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        threading.Thread(target=httpd.serve_forever, args=(.05,), daemon=True).start()
        return httpd

    def test_auth_sharing_reconnect_and_cleanup(self):
        camera = self.listen(Camera)
        camera.count = 0
        camera.disconnect = threading.Event()
        camera.stop = threading.Event()
        self.addCleanup(camera.stop.set)
        relay = mjpeg.Relay(lambda: http.client.HTTPConnection(*camera.server_address, timeout=3))
        config = wireless.AutomationConfig()
        config.udid = "target"
        endpoint = self.listen(server.Handler)

        def client(token):
            conn = http.client.HTTPConnection(*endpoint.server_address, timeout=4)
            self.addCleanup(conn.close)
            conn.request("GET", "/api/stream.mjpeg", headers={"X-Token": token})
            return conn.getresponse()

        with patch.multiple(server, VIDEO=relay, TOKEN="test", AUTOMATION=config, log=lambda _: None):
            with client("wrong") as denied:
                self.assertEqual(denied.status, 401)
                denied.read()
            self.assertEqual(camera.count, 0)
            with client("test") as first, client("test") as second:
                self.assertEqual(first.headers.get_boundary(), "iosframe")
                self.assertEqual(mjpeg.read_frame(first), mjpeg.read_frame(second))
                self.assertEqual(relay.status()["clients"], 2)
                self.assertEqual(camera.count, 1)
                camera.disconnect.set()
                for response in (first, second):
                    for _ in range(20):
                        if mjpeg.read_frame(response) == b"\xff\xd82\xff\xd9":
                            break
                    else:
                        self.fail("No new frame after reconnect")
                self.assertEqual(camera.count, 2)
            for _ in range(100):
                if not relay.running:
                    break
                time.sleep(.02)
            self.assertFalse(relay.running)
            self.assertEqual(relay.status()["clients"], 0)

    def test_reject_bad_frames(self):
        for length, data in [(20, b"short"), (17000000, b""), (4, b"abcd")]:
            with self.assertRaises(ValueError):
                mjpeg.read_frame(io.BytesIO(b"Content-Length: %d\r\n\r\n" % length + data))

    def test_never_substitute_other_phone(self):
        with patch.object(mjpeg, "list_device_records", return_value=[{"udid": "other"}]):
            with self.assertRaises(ConnectionError):
                mjpeg.open_camera("target", 9100)


if __name__ == "__main__":
    unittest.main()
