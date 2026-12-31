"""Measure WDA MJPEG on the paired target without saving screen content."""
import argparse
import json
import statistics
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lan-web"))
import wireless


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay", action="store_true", help="measure authenticated local lan-web relay")
    parser.add_argument("--seconds", type=int, default=30)
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--concurrent", action="store_true", help="alternate source and current app queries on local lan-web")
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    if args.relay:
        token = (Path(__file__).resolve().parents[1] / "lan-web/.token").read_text().strip()
        request = urllib.request.Request("http://127.0.0.1:8088/api/stream.mjpeg", headers={"X-Token": token})
    else:
        config = wireless.AutomationConfig.load()
        record = wireless.find_device_record(config.udid, wireless.list_device_records())
        if not record or not config.udid or record["pairingState"] != "paired" or record["tunnelState"] != "connected":
            raise SystemExit("Target must be paired and connected")
        if not record["tunnelIPAddress"] or not 1 <= args.port <= 65535 or args.seconds < 1:
            raise SystemExit("Invalid tunnel address, port or duration")
        url = wireless.wda_base_url(record["tunnelIPAddress"], args.port)
        request = urllib.request.Request(url + "/")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    stop = threading.Event()
    reads = []

    def reader():
        token = (Path(__file__).resolve().parents[1] / "lan-web/.token").read_text().strip()
        while not stop.is_set():
            source = len(reads) % 2 == 0
            req = urllib.request.Request("http://127.0.0.1:8088/api/" + ("source" if source else "app"),
                                         data=None if source else b'{"action":"current"}',
                                         headers={"X-Token": token, "Content-Type": "application/json"})
            try:
                with opener.open(req, timeout=20) as response:
                    payload = json.load(response)
                if source:
                    ok = bool(payload.get("ok") and payload.get("nodes"))
                else:
                    ok = bool(payload.get("ok") and payload.get("result", {}).get("bundleId"))
                reads.append(ok)
            except (OSError, ValueError):
                reads.append(False)
            stop.wait(2)

    times, sizes = [], []
    start = time.monotonic()
    worker = threading.Thread(target=reader, daemon=True)
    with opener.open(request, timeout=15) as stream:
        if "multipart/x-mixed-replace" not in stream.headers.get("Content-Type", ""):
            raise SystemExit("No MJPEG stream")
        if args.concurrent:
            worker.start()
        while time.monotonic() - start < args.seconds:
            line = stream.readline(2048)
            if not line:
                raise SystemExit("Stream closed")
            if not line.lower().startswith(b"content-length:"):
                continue
            size = int(line.split(b":")[1])
            if not 0 < size < 16000000 or stream.readline(2048).strip():
                raise SystemExit("Invalid MJPEG headers")
            data = stream.read(size)
            if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
                raise SystemExit("Invalid JPEG")
            times.append(time.monotonic())
            sizes.append(size)
    stop.set()
    if args.concurrent:
        worker.join(timeout=22)
    if len(times) < 2:
        raise SystemExit("Insufficient frames")
    elapsed = times[-1] - start
    gaps = [(b-a)*1000 for a,b in zip(times, times[1:])]
    print(json.dumps(dict(frames=len(times), seconds=round(elapsed, 2), fps=round(len(times)/elapsed, 2),
                          first_ms=round((times[0]-start)*1000), median_gap_ms=round(statistics.median(gaps)),
                          max_gap_ms=round(max(gaps)), Mbps=round(sum(sizes)*8/elapsed/1e6, 2),
                          reads_ok=sum(reads), reads_failed=reads.count(False))))


if __name__ == "__main__":
    main()
