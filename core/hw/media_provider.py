# -*- coding: utf-8 -*-
"""core.hw.media_provider — Modulares Audio-/Video-/Codec- & CameraX-Subsystem.

Unterstützt ohne ADB:
  - ``AudioRecord``: PCM-Sinuston, Stille, WAV-Datei oder JSONL-Replay
  - ``AudioTrack``: PCM-Capture im Ringpuffer + RMS-Pegel + HardwareBus-Events
  - ``MediaRecorder``: Aufnahme-Lifecycle + optionaler WAV-Output
  - ``MediaCodec``: Input/Output-Buffer-Queue (ByteBuffer Encode/Decode)
  - ``CameraX``: ``ProcessCameraProvider``, ``Preview``, ``ImageAnalysis`` (mit Live-Frames aus ``bus.camera``), ``ImageCapture``
"""
from __future__ import annotations

import io
import math
import os
import struct
import threading
import wave
from typing import Any, Dict, List, Optional

from core.java.objects import JArray, JObject, JString

AUDIO_SOURCES = ("sine_tone", "silence", "wav_file", "replay")


def _txt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, JString):
        return v.text or ""
    if isinstance(v, JObject) and "text" in v.fields:
        return str(v.fields["text"] or "")
    return str(v)


def _compute_rms_16le(pcm: bytes) -> float:
    n = len(pcm) // 2
    if n <= 0:
        return 0.0
    samples = struct.unpack_from(f"<{n}h", pcm)
    s2 = sum(x * x for x in samples)
    return round(math.sqrt(s2 / n) / 32768.0, 4)


class MediaProvider:
    """Modulares Backend für AudioRecord, AudioTrack, MediaRecorder, MediaCodec & CameraX."""

    def __init__(self, bus: Any) -> None:
        self.bus = bus
        self._lock = threading.RLock()
        self.audio_source: str = "sine_tone"
        self.tone_freq_hz: float = 440.0
        self.tone_amp: float = 0.35
        self.wav_path: str = ""
        self._wav_pcm: bytes = b""
        self._wav_pos: int = 0
        self._phase_idx: int = 0
        self.captured_audio: bytearray = bytearray()
        self.last_output_rms: float = 0.0
        self.recordings: List[Dict[str, Any]] = []
        self.codec_events: List[Dict[str, Any]] = []
        self.camerax_bindings: List[Dict[str, Any]] = []

    def set_audio_source(self, source: str) -> None:
        with self._lock:
            self.audio_source = source if source in AUDIO_SOURCES else "sine_tone"
        self.bus.emit("media", "info", "set_audio_source", "mic", self.audio_source)

    def set_tone_freq(self, hz: float) -> None:
        with self._lock:
            self.tone_freq_hz = max(20.0, min(20000.0, float(hz or 440.0)))
        self.bus.emit("media", "info", "set_tone_freq", "mic", f"{self.tone_freq_hz:.1f}Hz")

    def set_wav_path(self, path: str) -> int:
        pcm = b""
        p = (path or "").strip()
        if p and os.path.isfile(p):
            try:
                with wave.open(p, "rb") as wf:
                    pcm = wf.readframes(wf.getnframes())
            except Exception:
                with open(p, "rb") as fh:
                    pcm = fh.read()
        with self._lock:
            self.wav_path = p
            self._wav_pcm = pcm
            self._wav_pos = 0
            if pcm:
                self.audio_source = "wav_file"
        self.bus.emit("media", "info", "set_wav_path", p, f"{len(pcm)}B")
        return len(pcm)

    def read_pcm_bytes(self, nbytes: int, sample_rate: int = 16000) -> bytes:
        n = max(2, min(262144, int(nbytes or 1024)))
        n -= n % 2
        sr = max(8000, int(sample_rate or 16000))
        with self._lock:
            src = self.audio_source
            freq = self.tone_freq_hz
            amp = self.tone_amp
            wp = self._wav_pcm
            wpos = self._wav_pos
            pidx = self._phase_idx

        if src == "replay":
            rep = self.bus.replayer.next_for("media", "audio_in")
            if isinstance(rep, (bytes, bytearray)) and rep:
                out = (bytes(rep) * ((n // len(rep)) + 1))[:n]
                self.bus.emit("media", "hw->app", "audio_in", "replay", f"{len(out)}B")
                return out

        rule = self.bus.rules.evaluate("media", "audio_in", "mic", b"")
        if rule is not None and rule.action in ("override", "inject") and rule.response_payload:
            pb = rule.payload_bytes()
            if pb:
                out = (pb * ((n // len(pb)) + 1))[:n]
                self.bus.emit("media", "hw->app", "audio_in", "rule", f"{len(out)}B", rule_hit=rule.name)
                return out

        if src == "silence":
            out = bytes(n)
        elif src == "wav_file" and wp:
            chunks = bytearray()
            pos = wpos
            while len(chunks) < n:
                take = min(n - len(chunks), len(wp) - pos)
                chunks.extend(wp[pos:pos + take])
                pos = (pos + take) % len(wp)
            with self._lock:
                self._wav_pos = pos
            out = bytes(chunks[:n])
        else:
            nsamples = n // 2
            scale = int(32767.0 * amp)
            vals = [
                max(-32768, min(32767, int(scale * math.sin(2.0 * math.pi * freq * (pidx + i) / sr))))
                for i in range(nsamples)
            ]
            with self._lock:
                self._phase_idx = (pidx + nsamples) % sr
            out = struct.pack(f"<{nsamples}h", *vals)

        self.bus.emit("media", "hw->app", "audio_in", src, f"{len(out)}B")
        return out

    def write_audio_output(self, pcm_bytes: bytes) -> int:
        raw = bytes(pcm_bytes or b"")
        if not raw:
            return 0
        with self._lock:
            self.captured_audio.extend(raw)
            if len(self.captured_audio) > 262144:
                del self.captured_audio[:-262144]
            self.last_output_rms = _compute_rms_16le(raw)
        self.bus.emit("media", "app->hw", "audio_out", "speaker", f"{len(raw)}B rms={self.last_output_rms}")
        return len(raw)

    def clear_captured_audio(self) -> None:
        with self._lock:
            self.captured_audio.clear()
            self.last_output_rms = 0.0


def _write_wav_file(path: str, pcm: bytes, sr: int = 16000) -> bool:
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(pcm)
        return True
    except Exception:
        return False


def install_media_stubs(stubs: Any, bus: Any = None) -> Optional[MediaProvider]:
    """Verdrahtet AudioRecord, AudioTrack, MediaRecorder, MediaCodec & CameraX auf ``MediaProvider``."""
    if stubs is None:
        return None
    from core.hw.bus import attach_hw_bus

    b = attach_hw_bus(stubs, bus)
    if b.media is None:
        b.register_provider("media", MediaProvider(b))
    prov0: MediaProvider = b.media

    def _prov() -> MediaProvider:
        hb = getattr(stubs, "_hw_bus", None)
        return getattr(hb, "media", None) or prov0

    def _cam():
        hb = getattr(stubs, "_hw_bus", None)
        return getattr(hb, "camera", None) or getattr(b, "camera", None)

    # ---- 1. AudioRecord ----
    AR = "Landroid/media/AudioRecord;"
    stubs.register(AR, "getMinBufferSize", "(III)I", lambda a: 2048)
    for _ar_sig in ("(IIIII)V", "(Landroid/media/AudioAttributes;Landroid/media/AudioFormat;II)V"):
        stubs.register(AR, "<init>", _ar_sig,
                       lambda a: (a[0].fields.update({"_sr": int(a[2]) if len(a) > 2 and isinstance(a[2], int) else 16000, "_state": 1, "_rec": False}), None)[1] if a and isinstance(a[0], JObject) else None)
    stubs.register(AR, "getState", "()I", lambda a: int(a[0].fields.get("_state", 1)) if a and isinstance(a[0], JObject) else 1)
    stubs.register(AR, "getRecordingState", "()I", lambda a: 3 if (a and isinstance(a[0], JObject) and a[0].fields.get("_rec")) else 1)
    stubs.register(AR, "startRecording", "()V", lambda a: a[0].fields.__setitem__("_rec", True) if a and isinstance(a[0], JObject) else None)
    stubs.register(AR, "stop", "()V", lambda a: a[0].fields.__setitem__("_rec", False) if a and isinstance(a[0], JObject) else None)
    stubs.register(AR, "release", "()V", lambda a: a[0].fields.__setitem__("_state", 0) if a and isinstance(a[0], JObject) else None)

    def _ar_read_bytes(a):
        if len(a) < 4 or not isinstance(a[1], JArray):
            return 0
        off, sz = int(a[2]), max(0, int(a[3]))
        sr = int(a[0].fields.get("_sr", 16000)) if isinstance(a[0], JObject) else 16000
        raw = _prov().read_pcm_bytes(sz, sr)
        for i, byte_val in enumerate(raw[:sz]):
            idx = off + i
            while idx >= len(a[1].data):
                a[1].data.append(0)
            a[1].data[idx] = byte_val - 256 if byte_val >= 128 else byte_val
        return len(raw[:sz])

    def _ar_read_shorts(a):
        if len(a) < 4 or not isinstance(a[1], JArray):
            return 0
        off, cnt = int(a[2]), max(0, int(a[3]))
        sr = int(a[0].fields.get("_sr", 16000)) if isinstance(a[0], JObject) else 16000
        raw = _prov().read_pcm_bytes(cnt * 2, sr)
        ns = min(cnt, len(raw) // 2)
        vals = struct.unpack_from(f"<{ns}h", raw)
        for i, sval in enumerate(vals):
            idx = off + i
            while idx >= len(a[1].data):
                a[1].data.append(0)
            a[1].data[idx] = sval
        return ns

    def _ar_read_bb(a):
        if len(a) < 3 or not isinstance(a[1], JObject):
            return 0
        sz = max(0, int(a[2]))
        sr = int(a[0].fields.get("_sr", 16000)) if isinstance(a[0], JObject) else 16000
        raw = _prov().read_pcm_bytes(sz, sr)
        a[1].fields["buf"] = bytearray(raw)
        a[1].fields["_bytes"] = raw
        a[1].fields["limit"] = len(raw)
        return len(raw)

    stubs.register(AR, "read", "([BII)I", _ar_read_bytes)
    stubs.register(AR, "read", "([BIII)I", _ar_read_bytes)
    stubs.register(AR, "read", "([SII)I", _ar_read_shorts)
    stubs.register(AR, "read", "([SIII)I", _ar_read_shorts)
    stubs.register(AR, "read", "(Ljava/nio/ByteBuffer;I)I", _ar_read_bb)

    # ---- 2. AudioTrack ----
    AT = "Landroid/media/AudioTrack;"
    stubs.register(AT, "getMinBufferSize", "(III)I", lambda a: 2048)
    for _at_sig in ("(IIIIII)V", "(Landroid/media/AudioAttributes;Landroid/media/AudioFormat;III)V"):
        stubs.register(AT, "<init>", _at_sig, lambda a: a[0].fields.update({"_state": 1, "_play": False}) if a and isinstance(a[0], JObject) else None)
    stubs.register(AT, "getState", "()I", lambda a: int(a[0].fields.get("_state", 1)) if a and isinstance(a[0], JObject) else 1)
    stubs.register(AT, "play", "()V", lambda a: a[0].fields.__setitem__("_play", True) if a and isinstance(a[0], JObject) else None)
    stubs.register(AT, "pause", "()V", lambda a: a[0].fields.__setitem__("_play", False) if a and isinstance(a[0], JObject) else None)
    stubs.register(AT, "stop", "()V", lambda a: a[0].fields.__setitem__("_play", False) if a and isinstance(a[0], JObject) else None)
    stubs.register(AT, "flush", "()V", lambda a: None)
    stubs.register(AT, "release", "()V", lambda a: a[0].fields.__setitem__("_state", 0) if a and isinstance(a[0], JObject) else None)

    def _at_write_bytes(a):
        if len(a) < 4 or not isinstance(a[1], JArray):
            return 0
        off, sz = max(0, int(a[2])), max(0, int(a[3]))
        sl = a[1].data[off:off + sz]
        _prov().write_audio_output(bytes(int(x) & 0xFF for x in sl))
        return len(sl)

    def _at_write_shorts(a):
        if len(a) < 4 or not isinstance(a[1], JArray):
            return 0
        off, cnt = max(0, int(a[2])), max(0, int(a[3]))
        sl = [int(x) for x in a[1].data[off:off + cnt]]
        _prov().write_audio_output(struct.pack(f"<{len(sl)}h", *[max(-32768, min(32767, v)) for v in sl]))
        return len(sl)

    stubs.register(AT, "write", "([BII)I", _at_write_bytes)
    stubs.register(AT, "write", "([SII)I", _at_write_shorts)

    # ---- 3. MediaRecorder ----
    MR = "Landroid/media/MediaRecorder;"
    for _msig in ("()V", "(Landroid/content/Context;)V"):
        stubs.register(MR, "<init>", _msig, lambda a: a[0].fields.update({"_rec": False, "_out": ""}) if a and isinstance(a[0], JObject) else None)
    for _mn, _ms in (
        ("setAudioSource", "(I)V"), ("setVideoSource", "(I)V"),
        ("setOutputFormat", "(I)V"), ("setAudioEncoder", "(I)V"),
        ("setVideoEncoder", "(I)V"), ("setVideoSize", "(II)V"),
        ("setVideoFrameRate", "(I)V"), ("setAudioSamplingRate", "(I)V"),
        ("setMaxDuration", "(I)V"), ("prepare", "()V"), ("reset", "()V"), ("release", "()V"),
    ):
        stubs.register(MR, _mn, _ms, lambda a: None)
    stubs.register(MR, "setOutputFile", "(Ljava/lang/String;)V",
                   lambda a: a[0].fields.__setitem__("_out", _txt(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)

    def _mr_start(a):
        if a and isinstance(a[0], JObject):
            a[0].fields["_rec"] = True
            pcm = _prov().read_pcm_bytes(3200, 16000)
            outp = str(a[0].fields.get("_out", "") or "")
            if outp:
                _write_wav_file(outp, pcm, 16000)
            _prov().recordings.append({"out": outp, "bytes": len(pcm)})
            _prov().bus.emit("media", "app->hw", "recorder_start", outp or "mem", f"{len(pcm)}B")
        return None

    def _mr_stop(a):
        if a and isinstance(a[0], JObject):
            a[0].fields["_rec"] = False
            _prov().bus.emit("media", "app->hw", "recorder_stop", str(a[0].fields.get("_out", "")), "ok")
        return None

    stubs.register(MR, "start", "()V", _mr_start)
    stubs.register(MR, "stop", "()V", _mr_stop)

    # ---- 4. MediaCodec ----
    MC = "Landroid/media/MediaCodec;"
    MCB = "Landroid/media/MediaCodec$BufferInfo;"
    MF = "Landroid/media/MediaFormat;"

    stubs.register(MF, "createVideoFormat", f"(Ljava/lang/String;II){MF}", lambda a: JObject(MF, {"mime": _txt(a[0]), "w": int(a[1]), "h": int(a[2])}))
    stubs.register(MF, "createAudioFormat", f"(Ljava/lang/String;II){MF}", lambda a: JObject(MF, {"mime": _txt(a[0]), "sr": int(a[1]), "ch": int(a[2])}))
    stubs.register(MCB, "<init>", "()V", lambda a: a[0].fields.update({"offset": 0, "size": 0, "presentationTimeUs": 0, "flags": 0}) if a and isinstance(a[0], JObject) else None)

    def _mk_codec(mime: str, is_enc: bool) -> JObject:
        in_bufs = [JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(4096), "cap": 4096, "limit": 4096, "pos": 0}) for _ in range(4)]
        out_bufs = [JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(4096), "cap": 4096, "limit": 0, "pos": 0}) for _ in range(4)]
        return JObject(MC, {"_mime": mime, "_enc": is_enc, "_in": in_bufs, "_out": out_bufs, "_out_q": []})

    stubs.register(MC, "createDecoderByType", f"(Ljava/lang/String;){MC}", lambda a: _mk_codec(_txt(a[0]), False))
    stubs.register(MC, "createEncoderByType", f"(Ljava/lang/String;){MC}", lambda a: _mk_codec(_txt(a[0]), True))
    stubs.register(MC, "createByCodecName", f"(Ljava/lang/String;){MC}", lambda a: _mk_codec(_txt(a[0]), "enc" in _txt(a[0]).lower()))
    stubs.register(MC, "configure", f"({MF}Landroid/view/Surface;Landroid/media/MediaCrypto;I)V", lambda a: None)
    stubs.register(MC, "start", "()V", lambda a: None)
    stubs.register(MC, "stop", "()V", lambda a: None)
    stubs.register(MC, "release", "()V", lambda a: None)
    stubs.register(MC, "dequeueInputBuffer", "(J)I", lambda a: 0)
    stubs.register(MC, "getInputBuffer", "(I)Ljava/nio/ByteBuffer;",
                   lambda a: (a[0].fields.get("_in") or [None])[int(a[1]) % 4] if len(a) > 1 and isinstance(a[0], JObject) else None)

    def _mc_queue_in(a):
        if len(a) < 5 or not isinstance(a[0], JObject):
            return None
        idx, off, sz, pts = int(a[1]), int(a[2]), int(a[3]), int(a[4])
        in_bb = (a[0].fields.get("_in") or [])[idx % 4]
        raw = bytes((in_bb.fields.get("buf") or b"")[off:off + sz]) if isinstance(in_bb, JObject) else b""
        out_idx = len(a[0].fields.setdefault("_out_q", [])) % 4
        out_bb = (a[0].fields.get("_out") or [])[out_idx]
        if isinstance(out_bb, JObject):
            out_bb.fields["buf"] = bytearray(raw)
            out_bb.fields["_bytes"] = raw
            out_bb.fields["limit"] = len(raw)
        a[0].fields["_out_q"].append((out_idx, len(raw), pts))
        _prov().codec_events.append({"op": "queueInputBuffer", "mime": a[0].fields.get("_mime", ""), "size": len(raw)})
        return None

    def _mc_deq_out(a):
        if len(a) < 2 or not isinstance(a[0], JObject):
            return -1
        q = a[0].fields.get("_out_q") or []
        if not q:
            return -1
        idx, sz, pts = q.pop(0)
        if isinstance(a[1], JObject):
            a[1].fields["offset"] = 0
            a[1].fields["size"] = sz
            a[1].fields["presentationTimeUs"] = pts
            a[1].fields["flags"] = 1
        return idx

    stubs.register(MC, "queueInputBuffer", "(IIIJI)V", _mc_queue_in)
    stubs.register(MC, "dequeueOutputBuffer", f"({MCB}J)I", _mc_deq_out)
    stubs.register(MC, "getOutputBuffer", "(I)Ljava/nio/ByteBuffer;",
                   lambda a: (a[0].fields.get("_out") or [None])[int(a[1]) % 4] if len(a) > 1 and isinstance(a[0], JObject) else None)
    stubs.register(MC, "releaseOutputBuffer", "(IZ)V", lambda a: None)

    # ---- 5. CameraX (ProcessCameraProvider, Preview, ImageAnalysis, ImageCapture) ----
    PCP = "Landroidx/camera/lifecycle/ProcessCameraProvider;"
    LF = "Lcom/google/common/util/concurrent/ListenableFuture;"
    PV = "Landroidx/camera/core/Preview;"
    PVB = "Landroidx/camera/core/Preview$Builder;"
    IA = "Landroidx/camera/core/ImageAnalysis;"
    IAB = "Landroidx/camera/core/ImageAnalysis$Builder;"
    IC = "Landroidx/camera/core/ImageCapture;"
    ICB = "Landroidx/camera/core/ImageCapture$Builder;"
    IP = "Landroidx/camera/core/ImageProxy;"
    IPP = "Landroidx/camera/core/ImageProxy$PlaneProxy;"

    def _mk_future(val):
        f = JObject(LF, {"$res": val, "$done": True})
        return f

    stubs.register(PCP, "getInstance", f"(Landroid/content/Context;){LF}", lambda a: _mk_future(JObject(PCP, {})))
    stubs.register(LF, "get", "()Ljava/lang/Object;", lambda a: a[0].fields.get("$res") if a and isinstance(a[0], JObject) else None)
    stubs.register(LF, "addListener", "(Ljava/lang/Runnable;Ljava/util/concurrent/Executor;)V",
                   lambda a: getattr(stubs, "vm", None).invoke_virtual(a[1], "run", "()V", (a[1],)) if len(a) > 1 and isinstance(a[1], JObject) and getattr(stubs, "vm", None) else None)
    stubs.register(PCP, "unbindAll", "()V", lambda a: None)

    for _bcls, _tcls in ((PVB, PV), (IAB, IA), (ICB, IC)):
        stubs.register(_bcls, "<init>", "()V", lambda a: a[0] if a else None)
        stubs.register(_bcls, "build", f"(){_tcls}", lambda a, t=_tcls: JObject(t, {}))

    stubs.register(PV, "setSurfaceProvider", "(Landroidx/camera/core/Preview$SurfaceProvider;)V",
                   lambda a: _cam().push_frame_to_active_view() if _cam() else None)

    def _ia_set_analyzer(a):
        if len(a) < 3 or not isinstance(a[2], JObject):
            return None
        analyzer = a[2]
        cam = _cam()
        raw = cam.get_current_frame_yuv420("0", 320, 240) if cam else bytes(320 * 240 * 3 // 2)
        bb = JObject("Ljava/nio/ByteBuffer;", {"buf": bytearray(raw), "limit": len(raw), "cap": len(raw), "pos": 0})
        pl = JObject(IPP, {"_buf": bb, "_row_stride": 320, "_px_stride": 1})
        ip = JObject(IP, {"_w": 320, "_h": 240, "_planes": JArray(f"[{IPP}", [pl])})
        vm = getattr(stubs, "vm", None)
        if vm is not None and hasattr(vm, "invoke_virtual"):
            try:
                vm.invoke_virtual(analyzer, "analyze", f"({IP})V", (analyzer, ip))
            except Exception:
                pass
        return None

    stubs.register(IA, "setAnalyzer", "(Ljava/util/concurrent/Executor;Landroidx/camera/core/ImageAnalysis$Analyzer;)V", _ia_set_analyzer)
    stubs.register(IP, "getWidth", "()I", lambda a: int(a[0].fields.get("_w", 320)) if a and isinstance(a[0], JObject) else 320)
    stubs.register(IP, "getHeight", "()I", lambda a: int(a[0].fields.get("_h", 240)) if a and isinstance(a[0], JObject) else 240)
    stubs.register(IP, "getPlanes", f"()[{IPP}", lambda a: a[0].fields.get("_planes") if a and isinstance(a[0], JObject) else JArray(f"[{IPP}", []))
    stubs.register(IP, "close", "()V", lambda a: None)
    stubs.register(IPP, "getBuffer", "()Ljava/nio/ByteBuffer;", lambda a: a[0].fields.get("_buf") if a and isinstance(a[0], JObject) else None)
    stubs.register(IPP, "getRowStride", "()I", lambda a: int(a[0].fields.get("_row_stride", 320)) if a and isinstance(a[0], JObject) else 320)

    def _pcp_bind(a):
        uc_cnt = max(0, len(a) - 3)
        _prov().camerax_bindings.append({"use_cases": uc_cnt})
        if _cam():
            _cam().push_frame_to_active_view()
        _prov().bus.emit("media", "info", "camerax_bind", f"{uc_cnt} use-cases", "ok")
        return JObject("Landroidx/camera/core/Camera;", {})

    stubs.register(PCP, "bindToLifecycle", "(Landroidx/lifecycle/LifecycleOwner;Landroidx/camera/core/CameraSelector;[Landroidx/camera/core/UseCase;)Landroidx/camera/core/Camera;", _pcp_bind)
    stubs.register(PCP, "bindToLifecycle", "(Landroidx/lifecycle/LifecycleOwner;Landroidx/camera/core/CameraSelector;Landroidx/camera/core/UseCase;)Landroidx/camera/core/Camera;", _pcp_bind)
    stubs.register(PCP, "bindToLifecycle", "(Landroidx/lifecycle/LifecycleOwner;Landroidx/camera/core/CameraSelector;Landroidx/camera/core/UseCase;Landroidx/camera/core/UseCase;)Landroidx/camera/core/Camera;", _pcp_bind)
    stubs.register(IC, "takePicture", "(Ljava/util/concurrent/Executor;Landroidx/camera/core/ImageCapture$OnImageCapturedCallback;)V",
                   lambda a: _cam().push_frame_to_active_view() if _cam() else None)
    return _prov()
