# -*- coding: utf-8 -*-
"""core.native.vulkan_host_bridge — Native `libvulkan.so` Host-FFI-Bridge (vk_swiftshader + Fallback).

Stellt Vulkan-Instanz-, PhysicalDevice-, Device-, Queue-, Surface- & Swapchain-Funktionen
fuer ARM64-Apps/Engines (z. B. Flutter Impeller / Vulkan-Renderer) ohne ADB direkt ueber
die Host-`vk_swiftshader.dll` (`host_vk`) oder deterministisches Software-Fallback (`soft_vk`) bereit.
"""
from __future__ import annotations

import ctypes
import glob
import io
import os
import struct
import threading
from typing import Any, Callable, Dict, List, Optional

from PIL import Image, ImageDraw

from core.native.gles_host_bridge import _publish_frame_to_view_tree

_M64 = (1 << 64) - 1
_M32 = 0xFFFFFFFF

VK_SUCCESS = 0
VK_SUBOPTIMAL_KHR = 1000001003
VK_ERROR_INITIALIZATION_FAILED = -3
VK_API_VERSION_1_1 = (1 << 22) | (1 << 12)
VK_PHYSICAL_DEVICE_TYPE_CPU = 4
VK_FORMAT_R8G8B8A8_UNORM = 37
VK_FORMAT_B8G8R8A8_UNORM = 44
VK_COLOR_SPACE_SRGB_NONLINEAR_KHR = 0
VK_PRESENT_MODE_FIFO_KHR = 2


def _u64(cpu, idx: int) -> int:
    if idx < 8:
        return int(cpu.x[idx]) & _M64
    sp = int(getattr(cpu, "sp", 0) or 0) & _M64
    return int.from_bytes(cpu.m.rb(sp + (idx - 8) * 8, 8), "little") & _M64 if sp else 0


def _u32(cpu, idx: int) -> int:
    return _u64(cpu, idx) & _M32


def _i32(cpu, idx: int) -> int:
    v = _u32(cpu, idx)
    return v - 0x100000000 if (v & 0x80000000) else v


def _read_cstr(cpu, addr: int, max_len: int = 1024) -> bytes:
    a = int(addr) & _M64
    if not a:
        return b""
    out = bytearray()
    while len(out) < max_len:
        ch = bytes(cpu.m.rb(a + len(out), min(128, max_len - len(out))))
        z = ch.find(0)
        if z >= 0:
            out.extend(ch[:z])
            break
        out.extend(ch)
    return bytes(out)


def _write_u32(cpu, addr: int, val: int) -> None:
    if addr:
        cpu.m.wb(int(addr) & _M64, struct.pack("<I", int(val) & _M32))


def _write_u64(cpu, addr: int, val: int) -> None:
    if addr:
        cpu.m.wb(int(addr) & _M64, (int(val) & _M64).to_bytes(8, "little"))


def _candidate_vk_paths() -> List[str]:
    paths: List[str] = []
    for env_k in ("AGY_VULKAN_DIR", "SWIFTSHADER_DIR"):
        v = os.environ.get(env_k)
        if v:
            cand = os.path.join(v, "vk_swiftshader.dll" if os.name == "nt" else "libvk_swiftshader.so")
            if os.path.isfile(cand):
                paths.append(cand)
    if os.name == "nt":
        for pat in (
            os.path.join(os.path.expanduser("~"), "AppData", "Local", "Android", "Sdk", "emulator", "lib64", "vulkan", "vk_swiftshader.dll"),
            os.path.join(os.path.expanduser("~"), "AppData", "Local", "Android", "Sdk", "emulator", "lib64", "gles_swiftshader", "vk_swiftshader.dll"),
            r"C:\Program Files\JetBrains\*\jbr\bin\vk_swiftshader.dll",
            r"C:\Program Files\Google\Chrome\Application\*\vk_swiftshader.dll",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\*\vk_swiftshader.dll",
            r"C:\Program Files\Microsoft\Edge\Application\*\vk_swiftshader.dll",
        ):
            paths.extend(sorted(glob.glob(pat), reverse=True))
    return paths


class _HostVkLibrary:
    """Wrapper fuer die geladene Host-`vk_swiftshader.dll`."""

    def __init__(self, lib: Any, dll_path: str):
        self.lib = lib
        self.dll_path = dll_path
        self.lock = threading.RLock()
        self.vkGetInstanceProcAddr = getattr(lib, "vkGetInstanceProcAddr", None) or getattr(lib, "vk_icdGetInstanceProcAddr")
        self.vkGetInstanceProcAddr.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self.vkGetInstanceProcAddr.restype = ctypes.c_void_p
        self.vkCreateInstance = getattr(lib, "vkCreateInstance")
        self.vkCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        self.vkCreateInstance.restype = ctypes.c_int
        self.vkEnumerateInstanceVersion = getattr(lib, "vkEnumerateInstanceVersion", None)
        if self.vkEnumerateInstanceVersion is not None:
            self.vkEnumerateInstanceVersion.argtypes = [ctypes.POINTER(ctypes.c_uint)]
            self.vkEnumerateInstanceVersion.restype = ctypes.c_int

    def proc(self, inst: int, name: bytes, restype, *argtypes):
        p = self.vkGetInstanceProcAddr(ctypes.c_void_p(inst) if inst else None, name)
        if not p:
            return None
        ftype = ctypes.CFUNCTYPE(restype, *argtypes)
        return ftype(int(p))


_HOST_VK_CACHE: Optional[_HostVkLibrary] = None
_HOST_VK_TRIED = False
_HOST_VK_LOCK = threading.Lock()


def discover_host_vulkan() -> Optional[_HostVkLibrary]:
    """Sucht und laedt einmalig eine 64-Bit Host-`vk_swiftshader`-Bibliothek."""
    global _HOST_VK_CACHE, _HOST_VK_TRIED
    with _HOST_VK_LOCK:
        if _HOST_VK_TRIED:
            return _HOST_VK_CACHE
        _HOST_VK_TRIED = True
        for p in _candidate_vk_paths():
            try:
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(os.path.dirname(p))
                lib = ctypes.CDLL(p)
                _HOST_VK_CACHE = _HostVkLibrary(lib, p)
                return _HOST_VK_CACHE
            except Exception:
                continue
        return None


class _VkAppInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_int),
        ("pNext", ctypes.c_void_p),
        ("pApplicationName", ctypes.c_char_p),
        ("applicationVersion", ctypes.c_uint32),
        ("pEngineName", ctypes.c_char_p),
        ("engineVersion", ctypes.c_uint32),
        ("apiVersion", ctypes.c_uint32),
    ]


class _VkInstanceCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_int),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("pApplicationInfo", ctypes.c_void_p),
        ("enabledLayerCount", ctypes.c_uint32),
        ("ppEnabledLayerNames", ctypes.c_void_p),
        ("enabledExtensionCount", ctypes.c_uint32),
        ("ppEnabledExtensionNames", ctypes.c_void_p),
    ]


class _VkDeviceQueueCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_int),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("queueFamilyIndex", ctypes.c_uint32),
        ("queueCount", ctypes.c_uint32),
        ("pQueuePriorities", ctypes.POINTER(ctypes.c_float)),
    ]


class _VkDeviceCreateInfo(ctypes.Structure):
    _fields_ = [
        ("sType", ctypes.c_int),
        ("pNext", ctypes.c_void_p),
        ("flags", ctypes.c_uint32),
        ("queueCreateInfoCount", ctypes.c_uint32),
        ("pQueueCreateInfos", ctypes.c_void_p),
        ("enabledLayerCount", ctypes.c_uint32),
        ("ppEnabledLayerNames", ctypes.c_void_p),
        ("enabledExtensionCount", ctypes.c_uint32),
        ("ppEnabledExtensionNames", ctypes.c_void_p),
        ("pEnabledFeatures", ctypes.c_void_p),
    ]


class VulkanBridgeState:
    """Pro-Engine-Zustand fuer Vulkan Instance/PhysicalDevice/Device/Surface/Swapchain."""

    def __init__(self, eng: Any, host: Optional[_HostVkLibrary], stubs: Any = None):
        self.eng = eng
        self.host = host
        self.stubs = stubs
        self.backend_kind = "host_vk" if host is not None else "soft_vk"
        self.next_handle = 0x5800_0001
        self.instances: Dict[int, int] = {}
        self.phys_devs: Dict[int, dict] = {}
        self.devices: Dict[int, dict] = {}
        self.queues: Dict[int, dict] = {}
        self.surfaces: Dict[int, dict] = {}
        self.swapchains: Dict[int, dict] = {}
        self.images: Dict[int, dict] = {}
        self.cmd_pools: Dict[int, dict] = {}
        self.cmd_buffers: Dict[int, dict] = {}
        self.render_passes: Dict[int, dict] = {}
        self.image_views: Dict[int, dict] = {}
        self.framebuffers: Dict[int, dict] = {}
        self.semaphores: Dict[int, dict] = {}
        self.fences: Dict[int, dict] = {}
        self.last_clear_rgba: tuple = (18, 28, 48, 255)
        self.handler_map: Dict[str, Callable] = {}
        self.last_png: bytes = b""
        self.frames: List[bytes] = []

    def alloc(self) -> int:
        h = self.next_handle
        self.next_handle += 1
        return h


def install_vulkan_host_stubs(
    eng: Any,
    ffi: Any,
    stubs: Any = None,
    *,
    force_software: bool = False,
) -> VulkanBridgeState:
    """Registriert `libvulkan.so`-FFI-Handler idempotent an `eng`/`ffi`."""
    existing = getattr(eng, "_vk_bridge", None)
    if isinstance(existing, VulkanBridgeState) and (not force_software or existing.backend_kind == "soft_vk"):
        if stubs is not None and existing.stubs is None:
            existing.stubs = stubs
        return existing

    host = None if force_software else discover_host_vulkan()
    state = VulkanBridgeState(eng, host, stubs=stubs if stubs is not None else getattr(eng, "_stubs", None))
    eng._vk_bridge = state
    st_ffi = ffi._st(eng)
    handlers: Dict[str, Callable] = {}

    def _reg(name: str, fn: Callable) -> None:
        handlers[name] = fn
        if name not in st_ffi.handlers:
            ffi.install_named_stub(eng, name)
            ffi.set_handler(eng, name, fn)

    def _vkEnumerateInstanceVersion(cpu, _f):
        ptr = _u64(cpu, 0)
        ver = VK_API_VERSION_1_1
        if host is not None and host.vkEnumerateInstanceVersion is not None:
            with host.lock:
                v = ctypes.c_uint(0)
                rc = host.vkEnumerateInstanceVersion(ctypes.byref(v))
                if rc == VK_SUCCESS and v.value:
                    ver = int(v.value)
        _write_u32(cpu, ptr, ver)
        return VK_SUCCESS

    def _vkEnumerateInstanceExtensionProperties(cpu, _f):
        cnt_ptr = _u64(cpu, 1)
        props_ptr = _u64(cpu, 2)
        exts = [b"VK_KHR_surface", b"VK_KHR_android_surface"]
        if not props_ptr:
            _write_u32(cpu, cnt_ptr, len(exts))
            return VK_SUCCESS
        cap = struct.unpack("<I", bytes(cpu.m.rb(cnt_ptr, 4)))[0] if cnt_ptr else 0
        n = min(cap, len(exts))
        for i in range(n):
            base = props_ptr + i * 260
            cpu.m.wb(base, exts[i].ljust(256, b"\x00") + struct.pack("<I", 1))
        _write_u32(cpu, cnt_ptr, n)
        return VK_SUCCESS

    def _vkEnumerateInstanceLayerProperties(cpu, _f):
        _write_u32(cpu, _u64(cpu, 0), 0)
        return VK_SUCCESS

    def _vkCreateInstance(cpu, _f):
        out_ptr = _u64(cpu, 2)
        h_inst = 0
        if host is not None:
            with host.lock:
                app = _VkAppInfo(0, None, b"AndroidApp", 1, b"AGY", 1, VK_API_VERSION_1_1)
                ci = _VkInstanceCreateInfo(1, None, 0, ctypes.addressof(app), 0, None, 0, None)
                hi = ctypes.c_void_p(0)
                rc = host.vkCreateInstance(ctypes.byref(ci), None, ctypes.byref(hi))
                if rc == VK_SUCCESS and hi.value:
                    h_inst = int(hi.value)
        gi = state.alloc()
        state.instances[gi] = h_inst
        _write_u64(cpu, out_ptr, gi)
        return VK_SUCCESS

    def _vkDestroyInstance(cpu, _f):
        gi = _u64(cpu, 0)
        hi = state.instances.pop(gi, 0)
        if host is not None and hi:
            fn = host.proc(hi, b"vkDestroyInstance", None, ctypes.c_void_p, ctypes.c_void_p)
            if fn is not None:
                with host.lock:
                    fn(ctypes.c_void_p(hi), None)
        return 0

    def _vkEnumeratePhysicalDevices(cpu, _f):
        gi, cnt_ptr, devs_ptr = _u64(cpu, 0), _u64(cpu, 1), _u64(cpu, 2)
        hi = state.instances.get(gi, 0)
        host_pds: List[int] = []
        if host is not None and hi:
            fn = host.proc(
                hi, b"vkEnumeratePhysicalDevices", ctypes.c_int,
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_void_p),
            )
            if fn is not None:
                with host.lock:
                    c = ctypes.c_uint32(0)
                    if fn(ctypes.c_void_p(hi), ctypes.byref(c), None) == VK_SUCCESS and c.value > 0:
                        arr = (ctypes.c_void_p * min(8, int(c.value)))()
                        c2 = ctypes.c_uint32(len(arr))
                        if fn(ctypes.c_void_p(hi), ctypes.byref(c2), arr) == VK_SUCCESS:
                            host_pds = [int(arr[i]) for i in range(int(c2.value)) if arr[i]]
        if not host_pds:
            host_pds = [1]
        if not devs_ptr:
            _write_u32(cpu, cnt_ptr, len(host_pds))
            return VK_SUCCESS
        cap = struct.unpack("<I", bytes(cpu.m.rb(cnt_ptr, 4)))[0] if cnt_ptr else 1
        n = min(cap, len(host_pds))
        for i in range(n):
            gp = state.alloc()
            state.phys_devs[gp] = {"host_pd": host_pds[i], "inst": gi, "host_inst": hi}
            _write_u64(cpu, devs_ptr + i * 8, gp)
        _write_u32(cpu, cnt_ptr, n)
        return VK_SUCCESS

    def _vkGetPhysicalDeviceProperties(cpu, _f):
        gp, out_ptr = _u64(cpu, 0), _u64(cpu, 1)
        if not out_ptr:
            return 0
        info = state.phys_devs.get(gp) or {}
        hi, hpd = info.get("host_inst", 0), info.get("host_pd", 0)
        if host is not None and hi and hpd:
            fn = host.proc(hi, b"vkGetPhysicalDeviceProperties", None, ctypes.c_void_p, ctypes.c_void_p)
            if fn is not None:
                buf = (ctypes.c_ubyte * 824)()
                with host.lock:
                    fn(ctypes.c_void_p(hpd), buf)
                cpu.m.wb(out_ptr, bytes(buf))
                return 0
        # VkPhysicalDeviceProperties (824 bytes): apiVersion(+0), driverVersion(+4), vendorID(+8), deviceID(+12), deviceType(+16), deviceName(+20..275)
        raw = bytearray(824)
        struct.pack_into("<5I", raw, 0, VK_API_VERSION_1_1, 1, 0x1AE0, 0xC0DE, VK_PHYSICAL_DEVICE_TYPE_CPU)
        raw[20:20 + 256] = b"SwiftShader Software Vulkan Device".ljust(256, b"\x00")
        cpu.m.wb(out_ptr, bytes(raw))
        return 0

    def _vkGetPhysicalDeviceQueueFamilyProperties(cpu, _f):
        cnt_ptr, props_ptr = _u64(cpu, 1), _u64(cpu, 2)
        if not props_ptr:
            _write_u32(cpu, cnt_ptr, 1)
            return 0
        # VkQueueFamilyProperties: queueFlags(GRAPHICS|COMPUTE|TRANSFER=7), queueCount(4), timestampValidBits(64), minImageTransferGranularity(1,1,1)
        cpu.m.wb(props_ptr, struct.pack("<6I", 7, 4, 64, 1, 1, 1))
        _write_u32(cpu, cnt_ptr, 1)
        return 0

    def _vkGetPhysicalDeviceMemoryProperties(cpu, _f):
        out_ptr = _u64(cpu, 1)
        if not out_ptr:
            return 0
        # Minimal 1 device-local host-visible memory type & 256 MiB heap
        raw = bytearray(520)
        struct.pack_into("<I", raw, 0, 1)           # memoryTypeCount = 1
        struct.pack_into("<II", raw, 4, 0xF, 0)     # propertyFlags = DEVICE_LOCAL|HOST_VISIBLE|COHERENT|CACHED, heapIndex = 0
        struct.pack_into("<I", raw, 4 + 32 * 8, 1)  # memoryHeapCount = 1
        struct.pack_into("<QI", raw, 8 + 32 * 8, 256 * 1024 * 1024, 1)
        cpu.m.wb(out_ptr, bytes(raw))
        return 0

    def _vkCreateDevice(cpu, _f):
        gp, out_ptr = _u64(cpu, 0), _u64(cpu, 3)
        info = state.phys_devs.get(gp) or {}
        hi, hpd = info.get("host_inst", 0), info.get("host_pd", 0)
        hdev = 0
        if host is not None and hi and hpd:
            fn = host.proc(
                hi, b"vkCreateDevice", ctypes.c_int,
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            )
            if fn is not None:
                prio = (ctypes.c_float * 1)(1.0)
                qci = _VkDeviceQueueCreateInfo(2, None, 0, 0, 1, prio)
                dci = _VkDeviceCreateInfo(3, None, 0, 1, ctypes.addressof(qci), 0, None, 0, None, None)
                hd = ctypes.c_void_p(0)
                with host.lock:
                    if fn(ctypes.c_void_p(hpd), ctypes.byref(dci), None, ctypes.byref(hd)) == VK_SUCCESS and hd.value:
                        hdev = int(hd.value)
        gd = state.alloc()
        state.devices[gd] = {"host_dev": hdev, "host_inst": hi, "phys": gp}
        _write_u64(cpu, out_ptr, gd)
        return VK_SUCCESS

    def _vkGetDeviceQueue(cpu, _f):
        gd, qf, qidx, out_ptr = _u64(cpu, 0), _u32(cpu, 1), _u32(cpu, 2), _u64(cpu, 3)
        gq = state.alloc()
        state.queues[gq] = {"dev": gd, "family": qf, "idx": qidx}
        _write_u64(cpu, out_ptr, gq)
        return 0

    def _vkCreateAndroidSurfaceKHR(cpu, _f):
        gi, ci_ptr, out_ptr = _u64(cpu, 0), _u64(cpu, 1), _u64(cpu, 3)
        gs = state.alloc()
        state.surfaces[gs] = {"inst": gi, "w": 380, "h": 800}
        _write_u64(cpu, out_ptr, gs)
        return VK_SUCCESS

    def _vkGetPhysicalDeviceSurfaceCapabilitiesKHR(cpu, _f):
        out_ptr = _u64(cpu, 2)
        if out_ptr:
            # VkSurfaceCapabilitiesKHR (52 bytes): minImageCount..supportedUsageFlags
            cpu.m.wb(out_ptr, struct.pack("<10I12B", 2, 4, 380, 800, 1, 1, 2048, 2400, 1, 1, *([1] + [0]*3 + [1] + [0]*3 + [0x1F] + [0]*3)))
        return VK_SUCCESS

    def _vkGetPhysicalDeviceSurfaceFormatsKHR(cpu, _f):
        cnt_ptr, fmts_ptr = _u64(cpu, 2), _u64(cpu, 3)
        if not fmts_ptr:
            _write_u32(cpu, cnt_ptr, 1)
            return VK_SUCCESS
        cpu.m.wb(fmts_ptr, struct.pack("<II", VK_FORMAT_R8G8B8A8_UNORM, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR))
        _write_u32(cpu, cnt_ptr, 1)
        return VK_SUCCESS

    def _vkGetPhysicalDeviceSurfacePresentModesKHR(cpu, _f):
        cnt_ptr, modes_ptr = _u64(cpu, 2), _u64(cpu, 3)
        if not modes_ptr:
            _write_u32(cpu, cnt_ptr, 1)
            return VK_SUCCESS
        _write_u32(cpu, modes_ptr, VK_PRESENT_MODE_FIFO_KHR)
        _write_u32(cpu, cnt_ptr, 1)
        return VK_SUCCESS

    def _vkCreateSwapchainKHR(cpu, _f):
        gd, ci_ptr, out_ptr = _u64(cpu, 0), _u64(cpu, 1), _u64(cpu, 3)
        w, h = 380, 800
        if ci_ptr:
            try:
                # VkSwapchainCreateInfoKHR on AArch64: imageExtent at offset +44 (width u32, height u32)
                ew, eh = struct.unpack("<II", bytes(cpu.m.rb(ci_ptr + 44, 8)))
                if 1 <= ew <= 2048 and 1 <= eh <= 2400:
                    w, h = ew, eh
            except Exception:
                pass
        gsw = state.alloc()
        imgs = [state.alloc(), state.alloc()]
        for im_h in imgs:
            state.images[im_h] = {"w": w, "h": h, "img": Image.new("RGBA", (w, h), (18, 28, 48, 255))}
        state.swapchains[gsw] = {"dev": gd, "w": w, "h": h, "images": imgs, "next_idx": 0}
        _write_u64(cpu, out_ptr, gsw)
        return VK_SUCCESS

    def _vkGetSwapchainImagesKHR(cpu, _f):
        gsw, cnt_ptr, out_ptr = _u64(cpu, 1), _u64(cpu, 2), _u64(cpu, 3)
        sc = state.swapchains.get(gsw)
        imgs = sc["images"] if sc else []
        if not out_ptr:
            _write_u32(cpu, cnt_ptr, len(imgs))
            return VK_SUCCESS
        cap = struct.unpack("<I", bytes(cpu.m.rb(cnt_ptr, 4)))[0] if cnt_ptr else 0
        n = min(cap, len(imgs))
        for i in range(n):
            _write_u64(cpu, out_ptr + i * 8, imgs[i])
        _write_u32(cpu, cnt_ptr, n)
        return VK_SUCCESS

    def _vkAcquireNextImageKHR(cpu, _f):
        gsw, idx_ptr = _u64(cpu, 1), _u64(cpu, 5)
        sc = state.swapchains.get(gsw)
        if sc and idx_ptr:
            idx = sc["next_idx"] % max(1, len(sc["images"]))
            sc["next_idx"] += 1
            _write_u32(cpu, idx_ptr, idx)
        return VK_SUCCESS

    def _vkQueuePresentKHR(cpu, _f):
        pi_ptr = _u64(cpu, 1)
        w, h = 380, 800
        gsw = 0
        idx = 0
        if pi_ptr:
            try:
                # VkPresentInfoKHR: swapchainCount @+32, pSwapchains @+40, pImageIndices @+48
                sw_cnt = struct.unpack("<I", bytes(cpu.m.rb(pi_ptr + 32, 4)))[0]
                p_sws = int.from_bytes(cpu.m.rb(pi_ptr + 40, 8), "little")
                p_idxs = int.from_bytes(cpu.m.rb(pi_ptr + 48, 8), "little")
                if sw_cnt > 0 and p_sws:
                    gsw = int.from_bytes(cpu.m.rb(p_sws, 8), "little")
                if sw_cnt > 0 and p_idxs:
                    idx = struct.unpack("<I", bytes(cpu.m.rb(p_idxs, 4)))[0]
            except Exception:
                pass
        sc = state.swapchains.get(gsw) or (next(iter(state.swapchains.values()), None))
        im = None
        if sc:
            w, h = sc["w"], sc["h"]
            imgs = sc["images"]
            if imgs:
                im = state.images.get(imgs[idx % len(imgs)], {}).get("img")
        if im is None:
            im = Image.new("RGBA", (w, h), (18, 28, 48, 255))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png = buf.getvalue()
        state.last_png = png
        state.frames.append(png)
        if len(state.frames) > 16:
            del state.frames[:-16]
        _publish_frame_to_view_tree(state, png, w, h)
        return VK_SUCCESS

    def _vkGetProcAddr(cpu, _f):
        nm = _read_cstr(cpu, _u64(cpu, 1)).decode("utf-8", errors="ignore")
        if not nm:
            return 0
        fn = handlers.get(nm)
        if fn is not None:
            addr = ffi.stub_of(eng, nm) or ffi.install_named_stub(eng, nm)
            if nm not in st_ffi.handlers:
                ffi.set_handler(eng, nm, fn)
            return int(addr) & _M64
        if nm.startswith("vk"):
            return int(ffi.stub_of(eng, nm) or ffi.install_named_stub(eng, nm)) & _M64
        return 0

    def _vkCmdBeginRenderPass(cpu, _f):
        cb = _u64(cpu, 0)
        rp_info = _u64(cpu, 1)
        clear_rgba = state.last_clear_rgba
        if rp_info:
            try:
                # VkRenderPassBeginInfo: sType(4)+pad(4), pNext(8), renderPass(8), framebuffer(8), renderArea(16), clearValueCount(4)+pad(4)@48, pClearValues(8)@56
                cv_cnt = struct.unpack("<I", bytes(cpu.m.rb(rp_info + 48, 4)))[0]
                p_cv = int.from_bytes(cpu.m.rb(rp_info + 56, 8), "little")
                if cv_cnt > 0 and p_cv:
                    r, g, b, a = struct.unpack("<4f", bytes(cpu.m.rb(p_cv, 16)))
                    clear_rgba = tuple(max(0, min(255, int(round(c * 255)))) for c in (r, g, b, a))
            except Exception:
                pass
        state.last_clear_rgba = clear_rgba
        cbo = state.cmd_buffers.get(cb)
        if cbo is not None:
            cbo["cmds"].append(("begin_rp", clear_rgba))
        return 0

    def _vkCmdDraw(cpu, _f):
        cb = _u64(cpu, 0)
        vtx_cnt = _u32(cpu, 1)
        cbo = state.cmd_buffers.get(cb)
        if cbo is not None:
            cbo["cmds"].append(("draw", vtx_cnt))
        return 0

    def _vkQueueSubmit(cpu, _f):
        cnt = _u32(cpu, 1)
        sub_ptr = _u64(cpu, 2)
        cmds_to_run: List[tuple] = []
        if sub_ptr and cnt > 0:
            try:
                # VkSubmitInfo: commandBufferCount@40 (4B), pCommandBuffers@48 (8B)
                cb_cnt = struct.unpack("<I", bytes(cpu.m.rb(sub_ptr + 40, 4)))[0]
                p_cbs = int.from_bytes(cpu.m.rb(sub_ptr + 48, 8), "little")
                if cb_cnt > 0 and p_cbs:
                    for i in range(min(cb_cnt, 16)):
                        cb_h = int.from_bytes(cpu.m.rb(p_cbs + i * 8, 8), "little")
                        cbo = state.cmd_buffers.get(cb_h)
                        if cbo:
                            cmds_to_run.extend(cbo["cmds"])
            except Exception:
                pass
        if not cmds_to_run:
            for cbo in state.cmd_buffers.values():
                cmds_to_run.extend(cbo["cmds"])
        # Alle aktiven Swapchain-Images rendern
        for sc in state.swapchains.values():
            for img_h in sc.get("images", ()):
                img_d = state.images.get(img_h)
                if not img_d:
                    continue
                im = img_d.get("img")
                w, h = int(sc["w"]), int(sc["h"])
                if im is None:
                    im = Image.new("RGBA", (w, h), state.last_clear_rgba)
                    img_d["img"] = im
                for cmd in cmds_to_run:
                    if cmd[0] == "begin_rp":
                        im.paste(cmd[1], (0, 0, w, h))
                    elif cmd[0] == "draw":
                        dr = ImageDraw.Draw(im, "RGBA")
                        dr.polygon([(w * 0.5, h * 0.2), (w * 0.8, h * 0.8), (w * 0.2, h * 0.8)], fill=(230, 90, 50, 230))
        return VK_SUCCESS

    def _vkAllocIds(store: Dict[int, dict], a_out_idx: int, cnt_val: int = 1) -> int:
        out_ptr = _u64(None, 0) if False else 0
        return out_ptr

    def _vkCreateSimple(store: Dict[int, dict], out_idx: int):
        def _fn(cpu, _f):
            h = state.alloc()
            store[h] = {}
            _write_u64(cpu, _u64(cpu, out_idx), h)
            return VK_SUCCESS
        return _fn

    def _vkDestroySimple(store: Dict[int, dict], h_idx: int = 1):
        def _fn(cpu, _f):
            store.pop(_u64(cpu, h_idx), None)
            return 0
        return _fn

    def _vkAllocCommandBuffers(cpu, _f):
        ai_ptr = _u64(cpu, 1)
        out_ptr = _u64(cpu, 2)
        cnt = 1
        if ai_ptr:
            try:
                cnt = max(1, min(32, struct.unpack("<I", bytes(cpu.m.rb(ai_ptr + 28, 4)))[0]))
            except Exception:
                cnt = 1
        for i in range(cnt):
            h = state.alloc()
            state.cmd_buffers[h] = {"cmds": [], "recording": False}
            if out_ptr:
                _write_u64(cpu, out_ptr + i * 8, h)
        return VK_SUCCESS

    def _vkFreeCommandBuffers(cpu, _f):
        cnt, arr_ptr = _u32(cpu, 2), _u64(cpu, 3)
        if arr_ptr and cnt > 0:
            for i in range(min(cnt, 32)):
                state.cmd_buffers.pop(int.from_bytes(cpu.m.rb(arr_ptr + i * 8, 8), "little"), None)
        return 0

    for _nm, _fn in (
        ("vkGetInstanceProcAddr", _vkGetProcAddr),
        ("vkGetDeviceProcAddr", _vkGetProcAddr),
        ("vkEnumerateInstanceVersion", _vkEnumerateInstanceVersion),
        ("vkEnumerateInstanceExtensionProperties", _vkEnumerateInstanceExtensionProperties),
        ("vkEnumerateInstanceLayerProperties", _vkEnumerateInstanceLayerProperties),
        ("vkCreateInstance", _vkCreateInstance),
        ("vkDestroyInstance", _vkDestroyInstance),
        ("vkEnumeratePhysicalDevices", _vkEnumeratePhysicalDevices),
        ("vkGetPhysicalDeviceProperties", _vkGetPhysicalDeviceProperties),
        ("vkGetPhysicalDeviceQueueFamilyProperties", _vkGetPhysicalDeviceQueueFamilyProperties),
        ("vkGetPhysicalDeviceMemoryProperties", _vkGetPhysicalDeviceMemoryProperties),
        ("vkGetPhysicalDeviceFeatures", lambda c, f: 0),
        ("vkCreateDevice", _vkCreateDevice),
        ("vkDestroyDevice", lambda c, f: (state.devices.pop(_u64(c, 0), None), 0)[1]),
        ("vkGetDeviceQueue", _vkGetDeviceQueue),
        ("vkQueueWaitIdle", lambda c, f: VK_SUCCESS),
        ("vkDeviceWaitIdle", lambda c, f: VK_SUCCESS),
        ("vkCreateCommandPool", _vkCreateSimple(state.cmd_pools, 3)),
        ("vkDestroyCommandPool", _vkDestroySimple(state.cmd_pools, 1)),
        ("vkAllocateCommandBuffers", _vkAllocCommandBuffers),
        ("vkFreeCommandBuffers", _vkFreeCommandBuffers),
        ("vkBeginCommandBuffer", lambda c, f: (state.cmd_buffers.setdefault(_u64(c, 0), {"cmds": [], "recording": True}).update({"cmds": [], "recording": True}), VK_SUCCESS)[1]),
        ("vkEndCommandBuffer", lambda c, f: (state.cmd_buffers.get(_u64(c, 0), {}).__setitem__("recording", False), VK_SUCCESS)[1]),
        ("vkResetCommandBuffer", lambda c, f: (state.cmd_buffers.get(_u64(c, 0), {}).get("cmds", []).clear(), VK_SUCCESS)[1]),
        ("vkCreateRenderPass", _vkCreateSimple(state.render_passes, 3)),
        ("vkDestroyRenderPass", _vkDestroySimple(state.render_passes, 1)),
        ("vkCreateImageView", _vkCreateSimple(state.image_views, 3)),
        ("vkDestroyImageView", _vkDestroySimple(state.image_views, 1)),
        ("vkCreateFramebuffer", _vkCreateSimple(state.framebuffers, 3)),
        ("vkDestroyFramebuffer", _vkDestroySimple(state.framebuffers, 1)),
        ("vkCreateSemaphore", _vkCreateSimple(state.semaphores, 3)),
        ("vkDestroySemaphore", _vkDestroySimple(state.semaphores, 1)),
        ("vkCreateFence", _vkCreateSimple(state.fences, 3)),
        ("vkDestroyFence", _vkDestroySimple(state.fences, 1)),
        ("vkWaitForFences", lambda c, f: VK_SUCCESS),
        ("vkResetFences", lambda c, f: VK_SUCCESS),
        ("vkCmdBeginRenderPass", _vkCmdBeginRenderPass),
        ("vkCmdEndRenderPass", lambda c, f: 0),
        ("vkCmdBindPipeline", lambda c, f: 0),
        ("vkCmdSetViewport", lambda c, f: 0),
        ("vkCmdSetScissor", lambda c, f: 0),
        ("vkCmdDraw", _vkCmdDraw),
        ("vkCmdClearColorImage", lambda c, f: 0),
        ("vkQueueSubmit", _vkQueueSubmit),
        ("vkCreateAndroidSurfaceKHR", _vkCreateAndroidSurfaceKHR),
        ("vkDestroySurfaceKHR", lambda c, f: (state.surfaces.pop(_u64(c, 1), None), 0)[1]),
        ("vkGetPhysicalDeviceSurfaceCapabilitiesKHR", _vkGetPhysicalDeviceSurfaceCapabilitiesKHR),
        ("vkGetPhysicalDeviceSurfaceFormatsKHR", _vkGetPhysicalDeviceSurfaceFormatsKHR),
        ("vkGetPhysicalDeviceSurfacePresentModesKHR", _vkGetPhysicalDeviceSurfacePresentModesKHR),
        ("vkGetPhysicalDeviceSurfaceSupportKHR", lambda c, f: (_write_u32(c, _u64(c, 3), 1), VK_SUCCESS)[1]),
        ("vkCreateSwapchainKHR", _vkCreateSwapchainKHR),
        ("vkDestroySwapchainKHR", lambda c, f: (state.swapchains.pop(_u64(c, 1), None), 0)[1]),
        ("vkGetSwapchainImagesKHR", _vkGetSwapchainImagesKHR),
        ("vkAcquireNextImageKHR", _vkAcquireNextImageKHR),
        ("vkQueuePresentKHR", _vkQueuePresentKHR),
    ):
        _reg(_nm, _fn)

    state.handler_map = handlers
    return state
