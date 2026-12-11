# -*- coding: utf-8 -*-
"""Block 5 Verification: GLES3 (FBO/Textures/VAO/DrawElements), Vulkan CommandBuffer & Media/Audio/CameraX."""
from __future__ import annotations

import io
import struct
import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.hw import (
    BleProvider,
    CameraProvider,
    HardwareBus,
    LocationSensorsProvider,
    MediaProvider,
    WifiProvider,
    attach_hw_bus,
)
from core.hw.media_provider import install_media_stubs
from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.objects import JArray, JObject, JString
from core.java.opengl_java_bridge import install_opengl_java_stubs
from core.java.view_tree import ViewNode, install_view_stubs
from core.native.engine_arm64 import Arm64Engine
from core.native.libc_stubs import install_libc_stubs
from core.native.vulkan_host_bridge import install_vulkan_host_stubs
from services.native_ffi_service import NativeFfiService


def _isolated_bus() -> HardwareBus:
    bus = HardwareBus()
    bus.register_provider("camera", CameraProvider(bus))
    bus.register_provider("ble", BleProvider(bus))
    bus.register_provider("wifi", WifiProvider(bus))
    bus.register_provider("location_sensors", LocationSensorsProvider(bus))
    bus.register_provider("media", MediaProvider(bus))
    return bus


def test_gles3_fbo_texture_vao_ubo_and_draw_elements():
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    root = ViewNode("FrameLayout", vid="r")
    sv = root.add(ViewNode("GLSurfaceView", vid="gl"))
    sv.bounds = (0, 0, 64, 64)
    tree.set_root(root)

    st = install_opengl_java_stubs(stubs, force_software=True)
    G3 = "Landroid/opengl/GLES30;"
    st.ensure_surface(64, 64)

    vaos = JArray("[I", [0])
    fbos = JArray("[I", [0])
    texs = JArray("[I", [0])
    stubs.resolve(G3, "glGenVertexArrays", "(I[II)V", [1, vaos, 0], True)
    stubs.resolve(G3, "glBindVertexArray", "(I)V", [vaos.data[0]], True)
    assert st.bound_vao == vaos.data[0] > 0

    stubs.resolve(G3, "glGenTextures", "(I[II)V", [1, texs, 0], True)
    stubs.resolve(G3, "glBindTexture", "(II)V", [0x0DE1, texs.data[0]], True)
    # 2x2 gruene Textur
    tex_rgba = bytes([20, 220, 40, 255] * 4)
    tex_bb = JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(tex_rgba), "limit": len(tex_rgba)})
    stubs.resolve(G3, "glTexImage2D", "(IIIIIIIILjava/nio/Buffer;)V", [0x0DE1, 0, 0x1908, 2, 2, 0, 0x1908, 0x1401, tex_bb], True)

    # FBO binden + Texture anhaengen
    stubs.resolve(G3, "glGenFramebuffers", "(I[II)V", [1, fbos, 0], True)
    stubs.resolve(G3, "glBindFramebuffer", "(II)V", [0x8D40, fbos.data[0]], True)
    stubs.resolve(G3, "glFramebufferTexture2D", "(IIIII)V", [0x8D40, 0x8CE0, 0x0DE1, texs.data[0], 0], True)
    assert stubs.resolve(G3, "glCheckFramebufferStatus", "(I)I", [0x8D40], True)[1] == 0x8CD5
    stubs.resolve(G3, "glBindFramebuffer", "(II)V", [0x8D40, 0], True)

    # UBO Bind + glDrawElements mit texturiertem Quad
    stubs.resolve(G3, "glBindBufferBase", "(III)V", [0x8A11, 2, 99], True)
    assert st.ubo_bindings[2] == 99

    vtx = struct.pack("<8f", -1.0, -1.0, 1.0, -1.0, 1.0, 1.0, -1.0, 1.0)
    vbo_bb = JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(vtx), "limit": len(vtx)})
    idx = struct.pack("<6H", 0, 1, 2, 0, 2, 3)
    ebo_bb = JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(idx), "limit": len(idx)})
    stubs.resolve(G3, "glVertexAttribPointer", "(IIIZILjava/nio/Buffer;)V", [0, 2, 0x1406, 0, 8, vbo_bb], True)
    stubs.resolve(G3, "glDrawElements", "(IIILjava/nio/Buffer;)V", [4, 6, 0x1403, ebo_bb], True)
    png = st.swap_and_publish(target_node=sv)
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    r, g, b, _a = im.getpixel((32, 32))
    assert g > 180 and r < 80


def test_vulkan_command_buffer_render_pass_draw_and_queue_submit():
    eng = Arm64Engine(backend="arm64mini")
    ffi = NativeFfiService(publish=False)
    install_libc_stubs(eng, ffi)
    stubs = AndroidStubs()
    tree = install_view_stubs(stubs)
    root = ViewNode("FrameLayout", vid="r")
    sv = root.add(ViewNode("SurfaceView", vid="vk_sv"))
    tree.set_root(root)

    vk = install_vulkan_host_stubs(eng, ffi, stubs=stubs, force_software=True)
    cpu = eng.cpu
    cpu.sp = 0x7FFF0000
    b = 0xA0000
    inst_p, cnt_p, pd_p, dev_p, sw_ci, sw_p = b, b + 8, b + 16, b + 24, b + 0x100, b + 0x200
    cp_p, cb_ai, cb_p, rp_p, fb_p = b + 0x220, b + 0x240, b + 0x280, b + 0x2A0, b + 0x2C0
    rp_bi, clear_v, sub_i, cbs_arr, sws_arr, pi_p, idx_p = b + 0x300, b + 0x380, b + 0x400, b + 0x480, b + 0x4A0, b + 0x500, b + 0x580

    cpu.x[2] = inst_p
    vk.handler_map["vkCreateInstance"](cpu, None)
    inst = int.from_bytes(cpu.m.rb(inst_p, 8), "little")
    cpu.m.wb(cnt_p, (1).to_bytes(4, "little"))
    cpu.x[0], cpu.x[1], cpu.x[2] = inst, cnt_p, pd_p
    vk.handler_map["vkEnumeratePhysicalDevices"](cpu, None)
    pd = int.from_bytes(cpu.m.rb(pd_p, 8), "little")
    cpu.x[0], cpu.x[3] = pd, dev_p
    vk.handler_map["vkCreateDevice"](cpu, None)
    dev = int.from_bytes(cpu.m.rb(dev_p, 8), "little")

    cpu.m.wb(sw_ci + 44, struct.pack("<II", 80, 80))
    cpu.x[0], cpu.x[1], cpu.x[3] = dev, sw_ci, sw_p
    vk.handler_map["vkCreateSwapchainKHR"](cpu, None)
    sw = int.from_bytes(cpu.m.rb(sw_p, 8), "little")

    cpu.x[0], cpu.x[3] = dev, cp_p
    vk.handler_map["vkCreateCommandPool"](cpu, None)
    cpu.m.wb(cb_ai + 28, (1).to_bytes(4, "little"))
    cpu.x[0], cpu.x[1], cpu.x[2] = dev, cb_ai, cb_p
    vk.handler_map["vkAllocateCommandBuffers"](cpu, None)
    cb = int.from_bytes(cpu.m.rb(cb_p, 8), "little")

    cpu.x[0], cpu.x[3] = dev, rp_p
    vk.handler_map["vkCreateRenderPass"](cpu, None)
    cpu.x[0], cpu.x[3] = dev, fb_p
    vk.handler_map["vkCreateFramebuffer"](cpu, None)

    # Begin CommandBuffer + BeginRenderPass (Blauer Clear) + Draw + End + QueueSubmit
    cpu.x[0] = cb
    vk.handler_map["vkBeginCommandBuffer"](cpu, None)
    cpu.m.wb(clear_v, struct.pack("<4f", 0.05, 0.25, 0.9, 1.0))
    cpu.m.wb(rp_bi + 48, (1).to_bytes(4, "little"))
    cpu.m.wb(rp_bi + 56, clear_v.to_bytes(8, "little"))
    cpu.x[0], cpu.x[1] = cb, rp_bi
    vk.handler_map["vkCmdBeginRenderPass"](cpu, None)
    cpu.x[0], cpu.x[1] = cb, 3
    vk.handler_map["vkCmdDraw"](cpu, None)
    cpu.x[0] = cb
    vk.handler_map["vkCmdEndRenderPass"](cpu, None)
    vk.handler_map["vkEndCommandBuffer"](cpu, None)

    cpu.m.wb(cbs_arr, cb.to_bytes(8, "little"))
    cpu.m.wb(sub_i + 40, (1).to_bytes(4, "little"))
    cpu.m.wb(sub_i + 48, cbs_arr.to_bytes(8, "little"))
    cpu.x[1], cpu.x[2] = 1, sub_i
    vk.handler_map["vkQueueSubmit"](cpu, None)

    cpu.m.wb(sws_arr, sw.to_bytes(8, "little"))
    cpu.m.wb(pi_p + 32, (1).to_bytes(4, "little"))
    cpu.m.wb(pi_p + 40, sws_arr.to_bytes(8, "little"))
    cpu.m.wb(pi_p + 48, idx_p.to_bytes(8, "little"))
    cpu.x[1] = pi_p
    vk.handler_map["vkQueuePresentKHR"](cpu, None)

    im = Image.open(io.BytesIO(vk.last_png)).convert("RGBA")
    # Eckpixel hat blauen ClearColor, Zentrum hat orangenes Triangle aus vkCmdDraw
    assert im.getpixel((5, 5))[2] > 180
    assert im.getpixel((40, 45))[0] > 180


def test_media_audiorecord_audiotrack_mediacodec_and_camerax(tmp_path):
    bus = _isolated_bus()
    vm = DalvikVM()
    vm_calls = []
    vm.invoke_virtual = lambda o, m, s, a: vm_calls.append((m, s, list(a)))
    stubs = AndroidStubs(vm=vm)
    attach_hw_bus(stubs, bus)
    tree = install_view_stubs(stubs)
    install_media_stubs(stubs, bus)

    # 1) AudioRecord (Sinuston -> PCM != 0)
    bus.media.set_audio_source("sine_tone")
    bus.media.set_tone_freq(500.0)
    AR = "Landroid/media/AudioRecord;"
    ar = JObject(AR, {})
    stubs.resolve(AR, "<init>", "(IIIII)V", [ar, 1, 16000, 16, 2, 2048], False)
    stubs.resolve(AR, "startRecording", "()V", [ar], False)
    pcm_arr = JArray("[B", [0] * 640)
    nread = stubs.resolve(AR, "read", "([BII)I", [ar, pcm_arr, 0, 640], False)[1]
    assert nread == 640
    assert any(x != 0 for x in pcm_arr.data)

    # 2) AudioTrack (Capture & RMS)
    AT = "Landroid/media/AudioTrack;"
    at = JObject(AT, {})
    stubs.resolve(AT, "<init>", "(IIIIII)V", [at, 3, 16000, 4, 2, 2048, 1], False)
    stubs.resolve(AT, "play", "()V", [at], False)
    stubs.resolve(AT, "write", "([BII)I", [at, pcm_arr, 0, 640], False)
    assert len(bus.media.captured_audio) == 640
    assert bus.media.last_output_rms > 0.01

    # 3) MediaRecorder -> WAV Datei
    MR = "Landroid/media/MediaRecorder;"
    mr = JObject(MR, {})
    wav_out = tmp_path / "rec.wav"
    stubs.resolve(MR, "<init>", "()V", [mr], False)
    stubs.resolve(MR, "setOutputFile", "(Ljava/lang/String;)V", [mr, JString(str(wav_out))], False)
    stubs.resolve(MR, "start", "()V", [mr], False)
    stubs.resolve(MR, "stop", "()V", [mr], False)
    assert wav_out.is_file() and wav_out.read_bytes()[:4] == b"RIFF"

    # 4) MediaCodec Queue/Dequeue Roundtrip
    MC = "Landroid/media/MediaCodec;"
    MCB = "Landroid/media/MediaCodec$BufferInfo;"
    codec = stubs.resolve(MC, "createEncoderByType", f"(Ljava/lang/String;){MC}", [JString("audio/mp4a-latm")], True)[1]
    in_idx = stubs.resolve(MC, "dequeueInputBuffer", "(J)I", [codec, 0], False)[1]
    in_bb = stubs.resolve(MC, "getInputBuffer", "(I)Ljava/nio/ByteBuffer;", [codec, in_idx], False)[1]
    in_bb.fields["buf"][:5] = b"FRAME"
    stubs.resolve(MC, "queueInputBuffer", "(IIIJI)V", [codec, in_idx, 0, 5, 1000, 0], False)
    binfo = JObject(MCB, {})
    out_idx = stubs.resolve(MC, "dequeueOutputBuffer", f"({MCB}J)I", [codec, binfo, 0], False)[1]
    out_bb = stubs.resolve(MC, "getOutputBuffer", "(I)Ljava/nio/ByteBuffer;", [codec, out_idx], False)[1]
    assert bytes(out_bb.fields["buf"])[:5] == b"FRAME"
    assert binfo.fields["size"] == 5

    # 5) CameraX ImageAnalysis + ImageProxy
    PCP = "Landroidx/camera/lifecycle/ProcessCameraProvider;"
    IA = "Landroidx/camera/core/ImageAnalysis;"
    fut = stubs.resolve(PCP, "getInstance", "(Landroid/content/Context;)Lcom/google/common/util/concurrent/ListenableFuture;", [None], True)[1]
    pcp = stubs.resolve("Lcom/google/common/util/concurrent/ListenableFuture;", "get", "()Ljava/lang/Object;", [fut], False)[1]
    assert isinstance(pcp, JObject)
    ia = stubs.resolve("Landroidx/camera/core/ImageAnalysis$Builder;", "build", f"(){IA}", [JObject("Landroidx/camera/core/ImageAnalysis$Builder;", {})], False)[1]
    analyzer = JObject("Landroidx/camera/core/ImageAnalysis$Analyzer;", {})
    stubs.resolve(IA, "setAnalyzer", "(Ljava/util/concurrent/Executor;Landroidx/camera/core/ImageAnalysis$Analyzer;)V", [ia, None, analyzer], False)
    analyzed = [c for c in vm_calls if c[0] == "analyze"]
    assert len(analyzed) == 1
    ip_obj = analyzed[0][2][1]
    assert stubs.resolve("Landroidx/camera/core/ImageProxy;", "getWidth", "()I", [ip_obj], False)[1] == 320
