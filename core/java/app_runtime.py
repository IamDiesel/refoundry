# -*- coding: utf-8 -*-
"""core.java.app_runtime — erkennt die UI-Runtime einer entpackten App (klassisch vs. JS/Engine).

Viele reale Apps (React Native, NativeScript, Flutter) bauen ihre Oberflaeche NICHT ueber statische
android.view-Aufrufe, sondern zur Laufzeit aus JS/Dart. `detect_runtime(root)` meldet das anhand von
Markerdateien, damit die Anzeige erklaeren kann, warum beim onCreate-Lauf kein View-Baum entsteht.
"""
from __future__ import annotations

import glob
import json
import os
import re
import xml.etree.ElementTree as ET

_SURFACE_SHELL_CLS = frozenset({
    "View", "ViewGroup", "FrameLayout", "LinearLayout",
    "FlutterView", "FlutterSurfaceView", "FlutterTextureView", "FlutterImageView",
    "ReactRootView", "SurfaceView", "TextureView",
    "SplashView", "WebView", "SystemWebView", "CordovaWebViewImpl",
    "BridgeWebView", "AdaWebView", "DCloudWebView",
})


_RUNTIME_EXPLANATIONS = {
    "flutter": (
        "Flutter",
        "Flutter rendert selbst auf einer Surface (Skia); es gibt keine android.view-Hierarchie. "
        "Netzwerk läuft nativ in libapp.so/BoringSSL außerhalb von Dalvik/OkHttp — "
        "nutze '🔍 Engine-APIs' oder '🌐 Browser & Inspect'.",
    ),
    "react native (js)": (
        "React Native",
        "Die UI wird zur Laufzeit aus JS (index.android.bundle) gebaut; beim onCreate-Lauf "
        "entsteht kein statischer android.view-Baum.",
    ),
    "hybrid web": (
        "Hybrid Web",
        "Die UI basiert auf HTML/JS in Web-Assets (DCloud HTML5+ / Cordova / Capacitor / WebView) "
        "und wird über die WebView-Bridge bzw. den In-Phone-WebView-Controller dargestellt.",
    ),
    "nativescript": (
        "NativeScript",
        "Die UI wird zur Laufzeit aus JS gebaut (NativeScript-Runtime); kein statischer "
        "android.view-Baum.",
    ),
    "jetpack compose": (
        "Jetpack Compose",
        "Die App nutzt Jetpack Compose (deklarative Kotlin-UI); Composables werden "
        "über ComponentActivityKt.setContent / ComposeView komponiert.",
    ),
}


_DETECT_CACHE = {}
_ENGINE_DETAILS_CACHE = {}


def _manifest_sig(root):
    if not root:
        return ("", -1)
    ap = os.path.abspath(root)
    man = os.path.join(ap, "AndroidManifest.xml")
    try:
        st = os.stat(man)
        return (ap, int(st.st_mtime_ns))
    except OSError:
        return (ap, -1 if not os.path.isdir(ap) else 0)


def detect_runtime(root):
    """(label, erklaerung). label == '' = klassische android.view-App (oder unbekannt)."""
    key = _manifest_sig(root)
    if key[0] and key in _DETECT_CACHE:
        return _DETECT_CACHE[key]
    try:
        from core.java.runtime_detect import RUNTIME_PRIORITY

        def has(*parts):
            return os.path.exists(os.path.join(root, *parts))

        def lib(name):
            return bool(glob.glob(os.path.join(root, "lib", "*", name)))

        def smali(sub):
            for d in glob.glob(os.path.join(root, "smali*")):
                if os.path.isdir(os.path.join(d, *sub.split("/"))):
                    return True
            return False

        checks = {
            "flutter": lambda: lib("libflutter.so") or has("assets", "flutter_assets") or smali("io/flutter"),
            "react native (js)": lambda: (
                has("assets", "index.android.bundle")
                or lib("libreactnativejni.so")
                or lib("libhermes.so")
                or lib("libhermesvm.so")
                or smali("com/facebook/react")
            ),
            "hybrid web": lambda: (
                smali("io/dcloud")
                or os.path.isfile(os.path.join(root, "assets", "data", "dcloud_control.xml"))
                or os.path.isfile(os.path.join(root, "assets", "www", "index.html"))
                or os.path.isfile(os.path.join(root, "assets", "public", "index.html"))
                or os.path.isfile(os.path.join(root, "assets", "capacitor.config.json"))
                or smali("org/apache/cordova")
                or smali("com/getcapacitor")
            ),
            "nativescript": lambda: has("assets", "app") or lib("libNativeScript.so") or smali("com/tns"),
            "jetpack compose": lambda: smali("androidx/compose/runtime") or smali("androidx/activity/compose"),
        }
        res = ("", "")
        for k_rt in RUNTIME_PRIORITY:
            fn = checks.get(k_rt)
            if fn is not None and fn():
                res = _RUNTIME_EXPLANATIONS[k_rt]
                break
        if key[0] and len(_DETECT_CACHE) < 128:
            _DETECT_CACHE[key] = res
        return res
    except Exception:
        return ("", "")


def mount_inphone_runtime_if_needed(tree, app_root, stubs=None, on_async_update=None) -> tuple[bool, str]:
    """Deaktiviert (Schritt 2a): montiert keine aus Assets rekonstruierten Producer-UIs mehr."""
    _ = (tree, app_root, stubs, on_async_update)
    return (False, "")


_ENGINE_HOST_CLS = frozenset({
    "FlutterView", "FlutterSurfaceView", "FlutterTextureView", "FlutterImageView",
    "ReactRootView", "SplashView", "WebView", "SystemWebView",
    "CordovaWebViewImpl", "BridgeWebView", "AdaWebView", "DCloudWebView",
})


def is_unrendered_surface_shell(tree) -> bool:
    """True, wenn der ViewTree leer ist oder nur aus leeren Surface-/Splash-/WebView-Huellen besteht."""
    if tree is None or getattr(tree, "root", None) is None:
        return True
    try:
        nodes = list(tree.nodes())
    except Exception:
        return True
    if not nodes:
        return True
    has_engine_host = any(n.cls in _ENGINE_HOST_CLS for n in nodes)
    if has_engine_host:
        for n in nodes:
            if (getattr(n, "text", None) or "").strip() or getattr(n, "clickable", False):
                return False
            if n.cls in ("Button", "EditText", "CheckBox", "Switch", "RadioButton", "TextView"):
                return False
        return True
    for n in nodes:
        if n.cls not in _SURFACE_SHELL_CLS:
            return False
        if (getattr(n, "text", None) or "").strip() or getattr(n, "clickable", False):
            return False
        props = getattr(n, "props", None) or {}
        if props.get("drawable") or props.get("bg_drawable") or props.get("img"):
            return False
    return True


def inspect_engine_details(root) -> list[str]:
    """Liest generische Hinweise zu Native-Engine-Libs, Manifest-WebViews und Endpunkt-Configs (gecacht)."""
    out: list[str] = []
    if not root or not os.path.isdir(root):
        return out
    key = _manifest_sig(root)
    if key[0] and key in _ENGINE_DETAILS_CACHE:
        return list(_ENGINE_DETAILS_CACHE[key])
    try:
        libs = sorted({os.path.basename(p) for p in glob.glob(os.path.join(root, "lib", "*", "*.so"))})
        if libs:
            sample = ", ".join(libs[:5]) + (" ..." if len(libs) > 5 else "")
            out.append("Native Libs: %s" % sample)
    except Exception:
        pass
    try:
        man_path = os.path.join(root, "AndroidManifest.xml")
        if os.path.isfile(man_path):
            ans = "{http://schemas.android.com/apk/res/android}"
            r_el = ET.parse(man_path).getroot()
            app_el = r_el.find("application")
            if app_el is not None:
                aname = app_el.get(ans + "name") or ""
                if aname:
                    out.append("Application: %s" % aname)
                web_acts = []
                for act in app_el.findall("activity"):
                    nm = act.get(ans + "name") or ""
                    low = nm.lower()
                    if any(w in low for w in ("webview", "inappbrowser", "customtabs")):
                        web_acts.append(nm.rsplit(".", 1)[-1])
                if web_acts:
                    out.append("Web-Activities: %s" % ", ".join(sorted(set(web_acts))[:3]))
    except Exception:
        pass
    try:
        endpoints = []
        assets_dir = os.path.join(root, "assets")
        if os.path.isdir(assets_dir):
            safe_keys = ("HOST", "BASE_URL", "WEBSOCKET_URL", "USERPOOLID")
            for dp, _dn, fns in os.walk(assets_dir):
                for fn in fns:
                    low = fn.lower()
                    if not (".env" in low or ("config" in low and low.endswith(".json"))):
                        continue
                    fp = os.path.join(dp, fn)
                    if os.path.getsize(fp) > 65536:
                        continue
                    txt = open(fp, "r", encoding="utf-8", errors="replace").read()
                    if low.endswith(".json"):
                        data = json.loads(txt)
                        if isinstance(data, dict):
                            for k, v in data.items():
                                if k.upper() in safe_keys and v:
                                    endpoints.append("%s=%s" % (k, str(v)[:52]))
                    else:
                        for ln in txt.splitlines():
                            m = re.match(r"^\s*([A-Za-z0-9_]+)\s*=\s*(.+?)\s*$", ln)
                            if m and m.group(1).upper() in safe_keys:
                                endpoints.append("%s=%s" % (m.group(1), m.group(2)[:52]))
        if endpoints:
            out.append("Statische Asset-URLs (0 Live-Calls): " + "; ".join(dict.fromkeys(endpoints))[:110])
    except Exception:
        pass
    res = out[:4]
    if key[0] and len(_ENGINE_DETAILS_CACHE) < 128:
        _ENGINE_DETAILS_CACHE[key] = tuple(res)
    return res
