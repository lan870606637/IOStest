"""Opt-in repair of macOS pairing exceptions after a proxy client resets them."""
import ipaddress
import json
import re
import socket
import subprocess
import time
from pathlib import Path

from wireless import find_device_record


def networksetup(*args):
    return subprocess.check_output(
        ["/usr/sbin/networksetup", *args], stderr=subprocess.STDOUT,
        text=True, timeout=4,
    ).strip()


def local_addresses(values):
    result = []
    for value in values:
        addr, _, scope = value.partition("%")
        ip = ipaddress.IPv6Address(addr)
        if not (ip.is_link_local or ip in ipaddress.IPv6Network("fc00::/7")):
            raise ValueError("仅允许 IPv6 链路本地地址或唯一本地地址")
        if scope and not re.fullmatch(r"en[0-9]+", scope):
            raise ValueError("无效的网卡名称")
        result.append(str(ip) + ("%" + scope if scope else ""))
    return result


def discover(record, host):
    """Use the paired target's Bonjour name, never an address supplied by HTTP."""
    if not (record and record.get("pairingState") == "paired"
            and host in {h.lower() for h in record.get("localHostnames", [])}
            and re.fullmatch(r"[a-z0-9-]+[.]coredevice[.]local", host)):
        return []
    name = host.split(".")[0] + ".local."
    answers = socket.getaddrinfo(name, None, socket.AF_INET6, socket.SOCK_STREAM)
    addresses = set()
    for *_, (addr, _, _, scope) in answers:
        ip = ipaddress.IPv6Address(addr)
        if ip.is_link_local and scope:
            interface = socket.if_indextoname(scope)
            if re.fullmatch(r"en[0-9]+", interface):
                addresses.add(str(ip) + "%" + interface)
        elif ip in ipaddress.IPv6Network("fc00::/7"):
            addresses.add(str(ip))
    # Require an on-link neighbor. Ignore other interfaces, public IPs and
    # ambiguous answers from different devices advertising the same name.
    table = subprocess.check_output(["/usr/sbin/ndp", "-an"], timeout=4, text=True)
    neighbors = {}
    for line in table.splitlines():
        cols = line.split()
        if (len(cols) >= 3 and cols[0] in addresses
                and re.fullmatch(r"(?:[0-9a-f]{1,2}:){5}[0-9a-f]{1,2}", cols[1])
                and re.fullmatch(r"en[0-9]+", cols[2])):
            neighbors.setdefault((cols[1], cols[2]), set()).add(cols[0])
    if len(neighbors) != 1:
        return []
    found = next(iter(neighbors.values()))
    return sorted(found | {addr.split("%")[0] for addr in found})


def repair(service, addresses, port, owned=None):
    # Do not enable a disabled proxy or change unrelated proxy endpoints.
    proxy = networksetup("-getsecurewebproxy", service).splitlines()
    if not {"Enabled: Yes", "Server: 127.0.0.1", "Port: %d" % port}.issubset(proxy):
        return False
    old = networksetup("-getproxybypassdomains", service).splitlines()
    if old == ["There aren't any bypass domains set on %s." % service]:
        old = []
    if any(not item or item.startswith("-") or " " in item for item in old):
        raise ValueError("无法识别现有代理例外列表")
    previous = set(local_addresses((owned or {}).get(service, [])))
    wanted = local_addresses(addresses)
    keep = [item for item in old if item not in previous]
    merged = list(dict.fromkeys(keep + wanted))
    if set(old) == set(merged):
        return False
    networksetup("-setproxybypassdomains", service, *(merged or ["Empty"]))
    if not set(merged).issubset(networksetup("-getproxybypassdomains", service).splitlines()):
        raise ValueError("代理例外写入后校验失败")
    if owned is not None:
        owned[service] = sorted(set(wanted) - set(keep))
    return True


def maintain(config, log):
    settings = config.pairing_bypass
    state = Path(config.web_config_path).with_name(".pairing-proxy.json")
    try:
        owned = json.loads(state.read_text())
        if not isinstance(owned, dict):
            owned = {}
    except (OSError, ValueError):
        owned = {}
    try:
        services, port = settings["services"], settings["port"]
        host = config.wda_host.lower()
        if not (isinstance(services, list) and services and
                all(isinstance(x, str) and x and not x.startswith("-") for x in services)
                and isinstance(port, int) and 1 <= port <= 65535 and host.endswith(".coredevice.local")):
            raise ValueError()
    except (KeyError, TypeError, AttributeError, ValueError):
        log("pairingProxyBypass 配置无效，已跳过代理例外维护")
        return
    missed = 0
    while True:
        try:
            record = find_device_record(config.udid)
            addresses = discover(record, host)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
            addresses = []
        missed = 0 if addresses else missed + 1
        # Allow transient discovery gaps during a handover.
        if addresses or missed >= 4:
            for service in services:
                try:
                    if repair(service, addresses, port, owned):
                        temp = state.with_suffix(".tmp")
                        temp.write_text(json.dumps(owned))
                        temp.replace(state)
                        log("已同步 %s 的无线配对代理例外" % service)
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    log("无法同步 %s 的无线配对代理例外：%s" % (service, exc))
        time.sleep(15)
