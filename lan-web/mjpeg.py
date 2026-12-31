"""On-demand, latest-frame-only WDA MJPEG relay."""
import http.client
import threading
import time
from contextlib import closing, contextmanager

from wireless import find_device_record, list_device_records


def open_camera(udid, port):
    record = find_device_record(udid, list_device_records(timeout=4))
    if not (record and record["pairingState"] == "paired"
            and record["tunnelState"] == "connected" and record["tunnelIPAddress"]):
        raise ConnectionError("目标设备配对隧道不可用")
    # Re-resolve on each connection. Never accept a client-supplied host or redirect.
    return http.client.HTTPConnection(record["tunnelIPAddress"], port, timeout=5)


def read_frame(stream):
    length = None
    for _ in range(16):
        line = stream.readline(2048)
        if not line or not line.endswith(b"\n"):
            raise ConnectionError("MJPEG 数据中断")
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
        elif not line.strip() and length is not None:
            if not 0 < length <= 16_000_000:
                raise ValueError("JPEG 大小无效")
            data = stream.read(length)
            if len(data) != length or not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
                raise ValueError("JPEG 帧不完整")
            return data
    raise ValueError("MJPEG 帧头无效")


class Relay:
    def __init__(self, connect):
        self.connect = connect
        self.condition = threading.Condition()
        self.clients = 0
        self.running = False
        self.number = 0
        self.frame = None
        self.updated = 0
        self.connections = 0

    def status(self):
        with self.condition:
            return {"clients": self.clients, "upstreamConnectionsTotal": self.connections,
                    "live": self.frame is not None and time.monotonic() - self.updated < 3}

    @contextmanager
    def subscribe(self):
        with self.condition:
            self.clients += 1
            start = self.number
            if not self.running:
                self.running = True
                threading.Thread(target=self._run, daemon=True).start()
        try:
            yield start
        finally:
            with self.condition:
                self.clients -= 1
                if not self.clients:
                    self.frame = None
                    self.condition.notify_all()

    def next_frame(self, after, timeout):
        with self.condition:
            if self.condition.wait_for(lambda: self.number > after and self.frame is not None, timeout):
                return self.number, self.frame
            return None

    def _run(self):
        while True:
            with self.condition:
                if not self.clients:
                    self.running = False
                    return
            try:
                with closing(self.connect()) as connection:
                    connection.request("GET", "/")
                    with connection.getresponse() as stream:
                        if stream.status != 200 or stream.headers.get_content_type() != "multipart/x-mixed-replace":
                            raise ValueError("WDA 未返回 MJPEG")
                        with self.condition:
                            self.connections += 1
                        while True:
                            data = read_frame(stream)
                            with self.condition:
                                if not self.clients:
                                    break
                                self.number += 1
                                self.frame = data
                                self.updated = time.monotonic()
                                self.condition.notify_all()
            except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                with self.condition:
                    self.frame = None
                    self.condition.wait_for(lambda: not self.clients, timeout=1)


def serve(handler, relay):
    handler.close_connection = True
    with relay.subscribe() as start:
        item = relay.next_frame(start, 8)
        if item is None:
            return handler._send_json({"ok": False, "code": "stream_unavailable",
                                       "error": "未收到视频帧，请检查设备配对和 WDA 视频端口"}, 503)
        try:
            handler.connection.settimeout(5)
            handler.send_response(200)
            handler.send_header("Content-Type", "multipart/x-mixed-replace; boundary=iosframe")
            handler.send_header("Cache-Control", "no-store, private")
            handler.send_header("Connection", "close")
            handler.end_headers()
            while item:
                number, frame = item
                handler.wfile.write(b"--iosframe\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame))
                handler.wfile.write(frame)
                handler.wfile.write(b"\r\n")
                item = relay.next_frame(number, 12)
            handler.wfile.write(b"--iosframe--\r\n")
        except OSError:
            pass  # Reader closed or stopped consuming frames.
