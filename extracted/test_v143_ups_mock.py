import os, sys, asyncio, json
sys.path.insert(0, r"C:/Users/2721/Desktop/workbuddy/NAS-SSH-Client-dev-kit/source")
import ssh_core

FAKE_UPS_JSON = json.dumps({
    "status": True, "nut_server_enable": False, "usb_ups_connected": True,
    "snmp_ups_connected": False, "ups_master_ip": "",
    "ups_info": {"supplier": "APC", "product_mode": "BX1600MI-GR",
                 "battery_capacity": "88", "battery_capacity_low": "20",
                 "estimate_supply_time": 25, "auto_shutdown_time": 3},
})

def build_fake_raw():
    m = ssh_core.Session._DEVINFO_MARK_RE
    parts = []
    def mark(i): return f"__NSSH38_{i}__"
    sections = {0: "Linux 5.10.0", 1: "TC718HH19240B6E3", 12: "ugnas",
                23: FAKE_UPS_JSON, 24: "Error: Connection failure: Connection refused\n"}
    out = ""
    for i in range(0, 25):
        out += mark(i) + "\n" + sections.get(i, "") + "\n"
    return out

async def main():
    s = ssh_core.Session("t4", "mock", "127.0.0.1", 22, "root", "x", None, None)
    s.conn = object()  # 占位，不走真连接
    orig = ssh_core.Session._sudo_capture
    async def fake(self, cmd, timeout=25.0):
        if "_DEVINFO" in cmd or "__NSSH38_" in cmd:
            return build_fake_raw()
        return ""   # upsc 回退等
    ssh_core.Session._sudo_capture = fake
    info = await s.get_device_info()
    ssh_core.Session._sudo_capture = orig
    for k in ("ups_available","ups_connected","ups_source","ups_brand","ups_model",
              "ups_battery","ups_runtime_min"):
        print(f"{k}: {info.get(k)!r}")
    assert info["ups_connected"] is True
    assert info["ups_source"] == "usb"
    assert info["ups_brand"] == "APC"
    assert info["ups_model"] == "BX1600MI-GR"
    assert info["ups_battery"] == "88"
    assert info["ups_runtime_min"] == 25
    print("ALL-ASSERTIONS-OK")

asyncio.run(main())
