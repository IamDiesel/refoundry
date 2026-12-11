# -*- coding: utf-8 -*-
"""Block 3 Verification: Modular HardwareBus, Kamera, BLE Studio, Wi-Fi/mDNS, GPS/Sensoren & NFC."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.hw import (
    BleProvider,
    BleVirtualDevice,
    CameraProvider,
    HardwareBus,
    HardwareRule,
    LocationSensorsProvider,
    WifiProvider,
    attach_hw_bus,
    get_global_hw_bus,
)
from core.hw.camera_provider import install_camera_stubs
from core.hw.location_sensors_provider import install_location_sensors_stubs
from core.hw.wifi_provider import install_wifi_stubs, parse_netsh_wlan_output
from core.java.hardware_media_g9 import install_g9_stubs
from core.java.objects import JArray, JObject, JString


class _DummyStubs:
    def __init__(self, vm=None) -> None:
        self._stubs = {}
        self._by_name = {}
        self._broadcasts = []
        self._clock_ms = 1700000000000
        self.vm = vm

    def register(self, cls: str, name: str, sig: str, fn) -> None:
        self._stubs[(cls, name, sig)] = fn
        self._by_name[(name, sig)] = fn

    def resolve(self, cls: str, name: str, sig: str, args: list, is_static: bool = False):
        fn = self._stubs.get((cls, name, sig)) or self._by_name.get((name, sig))
        if fn is None:
            return None
        return fn(args)

    def trigger_broadcast(self, intent) -> int:
        self._broadcasts.append(intent)
        return 1

    def is_offline(self) -> bool:
        return False


class _RecordingVM:
    def __init__(self) -> None:
        self.calls = []
        self._methods = {}

    def _resolve_method(self, _cls, _decl, mname, sig):
        return (mname, sig)

    def _run_mdef(self, md, args):
        mname, sig = md
        self.calls.append((mname, sig, args))
        return None

    def invoke_virtual(self, obj, mname, sig, args):
        self.calls.append((mname, sig, list(args)))
        return None


def test_hw_bus_rules_and_recorder_jsonl_roundtrip(tmp_path):
    bus = HardwareBus()
    rule = HardwareRule(
        id="r1",
        name="UART Echo",
        subsystem="ble",
        op="write",
        target_pattern="*6e400002*",
        action="override",
        response_payload="4f4b21",
        notify_target="6e400003-b5a3-f393-e0a9-e50e24dcca9e",
    )
    bus.rules.add(rule)
    rfile = tmp_path / "rules.json"
    bus.rules.save_json(rfile)
    bus2 = HardwareBus()
    loaded_rules = bus2.rules.load_json(rfile)
    assert loaded_rules == 1
    hit = bus2.rules.evaluate("ble", "write", "6e400002-b5a3-f393-e0a9-e50e24dcca9e", b"AT")
    assert hit is not None and hit.id == "r1"

    bus.recorder.start()
    bus.emit("wifi", "in", "scan", "wlan", [{"ssid": "RecNet", "bssid": "00:11:22:33:44:55", "level": -42, "frequency": 5180}])
    bus.emit("ble", "hw->app", "read", "AA:BB:CC:DD:EE:01/2a19", b"\x63")
    cnt = bus.recorder.stop()
    assert cnt == 2
    jpath = tmp_path / "session.jsonl"
    assert bus.recorder.save_jsonl(jpath) == 2

    bus2.replayer.load_jsonl(jpath)
    rep_scan = bus2.replayer.next_for("wifi", "scan")
    assert isinstance(rep_scan, list) and rep_scan[0]["ssid"] == "RecNet"
    rep_ble = bus2.replayer.next_for("ble", "read", "2a19")
    assert rep_ble == b"\x63"


def test_camera_provider_qr_feed_rule_and_camera2_stubs(tmp_path):
    from PIL import Image

    bus = HardwareBus()
    cam = CameraProvider(bus)
    bus.register_provider("camera", cam)
    bus.register_provider("ble", BleProvider(bus))
    bus.register_provider("wifi", WifiProvider(bus))
    bus.register_provider("location_sensors", LocationSensorsProvider(bus))

    # QR generator
    cam.set_source("qr_generator")
    cam.set_qr_text("glassbox://pairing-42")
    qr_png = cam.get_current_frame_png(width=200, height=200)
    assert qr_png[:8] == b"\x89PNG\r\n\x1a\n"

    # Single image file_feed + folder cycling
    f1 = tmp_path / "frame1.png"
    f2 = tmp_path / "frame2.png"
    Image.new("RGB", (64, 64), (255, 0, 0)).save(f1)
    Image.new("RGB", (64, 64), (0, 255, 0)).save(f2)
    assert cam.set_feed_path(str(tmp_path)) == 2
    img_a = cam.capture_image("0", 64, 64)
    img_b = cam.capture_image("0", 64, 64)
    assert img_a.getpixel((10, 10))[:2] == (255, 0)
    assert img_b.getpixel((10, 10))[:2] == (0, 255)

    # Rule override on camera
    bus.rules.add(HardwareRule(
        id="cam_fixed",
        name="Cam QR Rule",
        subsystem="camera",
        op="capture",
        target_pattern="0",
        action="override",
        response_payload="qr:RULE-QR-99",
    ))
    cam_rule_png = cam.get_current_frame_png(width=120, height=120)
    assert len(cam_rule_png) > 100

    # Java Camera2 + ImageReader pipeline
    vm = _RecordingVM()
    stubs = _DummyStubs(vm)
    install_camera_stubs(stubs, bus)
    CM = "Landroid/hardware/camera2/CameraManager;"
    IR = "Landroid/media/ImageReader;"
    IM = "Landroid/media/Image;"
    IMP = "Landroid/media/Image$Plane;"
    ir_obj = stubs.resolve(IR, "newInstance", f"(IIII){IR}", [160, 120, 35, 2])
    listener = JObject("Landroid/media/ImageReader$OnImageAvailableListener;", {})
    stubs.resolve(IR, "setOnImageAvailableListener", "(Landroid/media/ImageReader$OnImageAvailableListener;Landroid/os/Handler;)V", [ir_obj, listener, None])
    surf = stubs.resolve(IR, "getSurface", "()Landroid/view/Surface;", [ir_obj])
    cam_cb = JObject("Landroid/hardware/camera2/CameraDevice$StateCallback;", {})
    stubs.resolve(CM, "openCamera", "(Ljava/lang/String;Landroid/hardware/camera2/CameraDevice$StateCallback;Landroid/os/Handler;)V", [None, JString("0"), cam_cb, None])
    opened = [c for c in vm.calls if c[0] == "onOpened"]
    assert opened
    cam_dev = opened[0][2][1]
    sess_cb = JObject("Landroid/hardware/camera2/CameraCaptureSession$StateCallback;", {})
    stubs.resolve("Landroid/hardware/camera2/CameraDevice;", "createCaptureSession", "(Ljava/util/List;Landroid/hardware/camera2/CameraCaptureSession$StateCallback;Landroid/os/Handler;)V", [cam_dev, JObject("Ljava/util/ArrayList;", {"__items": [surf]}), sess_cb, None])
    configured = [c for c in vm.calls if c[0] == "onConfigured"]
    assert configured
    sess = configured[0][2][1]
    crb = stubs.resolve("Landroid/hardware/camera2/CameraDevice;", "createCaptureRequest", "(I)Landroid/hardware/camera2/CaptureRequest$Builder;", [cam_dev, 1])
    stubs.resolve("Landroid/hardware/camera2/CaptureRequest$Builder;", "addTarget", "(Landroid/view/Surface;)V", [crb, surf])
    req = stubs.resolve("Landroid/hardware/camera2/CaptureRequest$Builder;", "build", "()Landroid/hardware/camera2/CaptureRequest;", [crb])
    stubs.resolve("Landroid/hardware/camera2/CameraCaptureSession;", "capture", "(Landroid/hardware/camera2/CaptureRequest;Landroid/hardware/camera2/CameraCaptureSession$CaptureCallback;Landroid/os/Handler;)I", [sess, req, None, None])
    assert any(c[0] == "onImageAvailable" for c in vm.calls)
    img_obj = stubs.resolve(IR, "acquireLatestImage", f"(){IM}", [ir_obj])
    planes = stubs.resolve(IM, "getPlanes", f"()[{IMP}", [img_obj])
    buf = stubs.resolve(IMP, "getBuffer", "()Ljava/nio/ByteBuffer;", [planes.data[0]])
    assert len(buf.fields["buf"]) == (160 * 120 * 3) // 2


def _make_isolated_bus() -> HardwareBus:
    bus = HardwareBus()
    bus.register_provider("camera", CameraProvider(bus))
    bus.register_provider("ble", BleProvider(bus))
    bus.register_provider("wifi", WifiProvider(bus))
    bus.register_provider("location_sensors", LocationSensorsProvider(bus))
    return bus


def test_ble_provider_studio_presets_auto_reply_notify_and_bleak():
    vm = _RecordingVM()
    stubs = _DummyStubs(vm)
    bus = attach_hw_bus(stubs, _make_isolated_bus())
    install_g9_stubs(stubs)
    uart_dev = bus.ble.add_preset("uart_nus", "AA:BB:CC:00:00:02")
    assert uart_dev.name == "Sim-BLE-UART"
    assert isinstance(bus.ble.host_adapter.is_available(), bool)

    # Rule: Write auf RX (6e400002) erzeugt Notify auf TX (6e400003)
    bus.rules.add(HardwareRule(
        id="uart_echo",
        name="UART Auto Pong",
        subsystem="ble",
        op="write",
        target_pattern="*6e400002*",
        action="override",
        response_payload="504f4e47",  # "PONG"
        notify_target="6e400003-b5a3-f393-e0a9-e50e24dcca9e",
    ))

    BA = "Landroid/bluetooth/BluetoothAdapter;"
    BD = "Landroid/bluetooth/BluetoothDevice;"
    BG = "Landroid/bluetooth/BluetoothGatt;"
    BGS = "Landroid/bluetooth/BluetoothGattService;"
    BGC = "Landroid/bluetooth/BluetoothGattCharacteristic;"

    adapter = stubs.resolve(BA, "getDefaultAdapter", f"(){BA}", [])
    rdev = stubs.resolve(BA, "getRemoteDevice", f"(Ljava/lang/String;){BD}", [adapter, JString("AA:BB:CC:00:00:02")])
    cb = JObject("Landroid/bluetooth/BluetoothGattCallback;", {})
    gatt = stubs.resolve(BD, "connectGatt", f"(Landroid/content/Context;ZLandroid/bluetooth/BluetoothGattCallback;){BG}", [rdev, None, 1, cb])
    stubs.resolve(BG, "discoverServices", "()Z", [gatt])
    svc = stubs.resolve(BG, "getService", f"(Ljava/util/UUID;){BGS}", [gatt, JString("6e400001-b5a3-f393-e0a9-e50e24dcca9e")])
    rx_char = stubs.resolve(BGS, "getCharacteristic", f"(Ljava/util/UUID;){BGC}", [svc, JString("6e400002-b5a3-f393-e0a9-e50e24dcca9e")])
    stubs.resolve(BGC, "setValue", "([B)Z", [rx_char, JArray("[B", list(b"PING"))])
    stubs.resolve(BG, "writeCharacteristic", f"({BGC})Z", [gatt, rx_char])

    changed = [c for c in vm.calls if c[0] == "onCharacteristicChanged"]
    assert len(changed) == 1
    assert bytes(changed[0][2][2].fields["_val"]) == b"PONG"
    assert any(p.op == "notify" and p.rule_hit == "UART Auto Pong" for p in bus.ble.packets)

    # MTU + manual notify
    stubs.resolve(BG, "requestMtu", "(I)Z", [gatt, 247])
    assert any(c[0] == "onMtuChanged" and c[2][2] == 247 for c in vm.calls)
    sent = bus.ble.send_notification("AA:BB:CC:00:00:02", "6e400003-b5a3-f393-e0a9-e50e24dcca9e", b"\x01\x02")
    assert sent >= 1


def test_wifi_provider_netsh_parser_nsd_and_location_sensors_nfc():
    sample_netsh = """
Interface name : Wi-Fi
There are 2 networks currently visible.

SSID 1 : FritzBox-5G
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : 11:22:33:44:55:66
         Signal             : 84%
         Radio type         : 802.11ax
         Channel            : 36

SSID 2 : LabNet
    Authentication          : WPA3-Personal
    BSSID 1                 : aa:bb:cc:dd:ee:ff
         Signal             : 50%
         Channel            : 6
"""
    parsed = parse_netsh_wlan_output(sample_netsh)
    assert len(parsed) == 2
    assert parsed[0]["ssid"] == "FritzBox-5G"
    assert parsed[0]["frequency"] == 5180
    assert parsed[0]["level"] == -58
    assert parsed[1]["frequency"] == 2437

    vm = _RecordingVM()
    stubs = _DummyStubs(vm)
    bus = attach_hw_bus(stubs, _make_isolated_bus())
    install_g9_stubs(stubs)
    bus.wifi.add_ap("Clinic-AP", "02:55:66:77:88:99", "[WPA2-PSK]", -40, 5200)
    bus.wifi.connect("Clinic-AP", ip="10.0.0.7")

    WM = "Landroid/net/wifi/WifiManager;"
    WI = "Landroid/net/wifi/WifiInfo;"
    scans = stubs.resolve(WM, "getScanResults", "()Ljava/util/List;", [None])
    assert any(ap.fields["SSID"].text == "Clinic-AP" for ap in scans.fields["__items"])
    winfo = stubs.resolve(WM, "getConnectionInfo", f"(){WI}", [None])
    assert stubs.resolve(WI, "getSSID", "()Ljava/lang/String;", [winfo]).text == '"Clinic-AP"'
    assert stubs.resolve(WI, "getFrequency", "()I", [winfo]) == 5200

    # GPS Route
    bus.location_sensors.set_route([{"lat": 52.52, "lon": 13.40, "alt": 35.0}, {"lat": 48.13, "lon": 11.57, "alt": 520.0}])
    wp1 = bus.location_sensors.step_route()
    assert abs(wp1["lat"] - 52.52) < 1e-4
    loc = stubs.resolve("Landroid/location/LocationManager;", "getLastKnownLocation", "(Ljava/lang/String;)Landroid/location/Location;", [None, JString("gps")])
    assert abs(loc.fields["_lat"] - 52.52) < 1e-4

    # SensorManager -> onSensorChanged
    SM = "Landroid/hardware/SensorManager;"
    SNS = "Landroid/hardware/Sensor;"
    SEL = "Landroid/hardware/SensorEventListener;"
    accel = stubs.resolve(SM, "getDefaultSensor", f"(I){SNS}", [None, 1])
    s_listener = JObject(SEL, {})
    stubs.resolve(SM, "registerListener", f"({SEL}{SNS}I)Z", [None, s_listener, accel, 3])
    hits = bus.location_sensors.push_sensor_event("accelerometer", [1.5, -2.0, 9.8])
    assert hits == 1
    ev_calls = [c for c in vm.calls if c[0] == "onSensorChanged"]
    assert len(ev_calls) == 1
    assert list(ev_calls[0][2][1].fields["values"].data) == pytest.approx([1.5, -2.0, 9.8])

    # NFC tag injection
    delivered = bus.location_sensors.inject_nfc_tag("04DEAD1122", ndef_text="patient://99")
    assert delivered >= 1
    assert getattr(stubs, "_last_nfc_tag", None) is not None
    tid = stubs.resolve("Landroid/nfc/Tag;", "getId", "()[B", [stubs._last_nfc_tag])
    assert bytes(tid.data) == bytes.fromhex("04DEAD1122")


def test_global_hw_bus_singleton_smoke():
    b = get_global_hw_bus()
    assert b.camera is not None
    assert b.ble is not None
    assert b.wifi is not None
    assert b.location_sensors is not None
