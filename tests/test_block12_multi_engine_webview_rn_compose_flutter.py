# -*- coding: utf-8 -*-
"""Block 12 Verification: Multi-Engine Durchstich (WebView-JS/DOM, RN TurboModules/Timers,
Compose Checkbox/Switch/BoxWithConstraints & GLES/Vulkan/Flutter Surface-Durchstich)."""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.objects import JObject, JString
from core.java.rn_hermes_bridge import HermesHostClient, TurboModuleRouter
from core.java.smali import load_into
from core.java.view_tree import ViewNode, ViewTree, install_view_stubs
from core.java.webview_bridge import (
    PlaywrightWebViewBackend,
    eval_webview_js,
    install_webview_grundset,
    render_html_into_webview,
)
from core.native.gles_host_bridge import GlesBridgeState, _publish_frame_to_view_tree


def test_ap12_1_webview_dom_statement_js_and_playwright_fallback():
    sm = """
.class public LJsBridge;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public echo(Ljava/lang/String;)Ljava/lang/String;
    .locals 0
    return-object p1
.end method
"""
    vm = DalvikVM()
    load_into(vm, sm)
    stubs = AndroidStubs(vm=vm)
    vm.runtime = stubs
    tree = install_view_stubs(stubs)
    install_webview_grundset(stubs, tree)

    wv_node = ViewNode("WebView", vid="wv1", props={"web_url": "https://example.test/form"})
    tree.set_root(wv_node)
    recv = JObject("Landroid/webkit/WebView;", {"$view": wv_node, "$js_interfaces": {"AndroidBridge": JObject("LJsBridge;", {})}})

    html = """
    <html><head><title>AppPage</title></head><body>
      <div style="display:none"><button id="secret_btn">Hidden</button></div>
      <div hidden><input id="hidden_inp" value="nope"/></div>
      <p id="status">Initial</p>
      <img id="hero" src="https://example.test/a.png" alt="HeroPic"/>
      <form action="/submit" method="POST">
        <input id="email" name="email" value="a@example.de"/>
        <select id="role" name="role">
          <option value="user">User</option>
          <option value="admin" selected>Admin</option>
        </select>
        <button id="go" type="submit">Go</button>
      </form>
      <script>
        let greeting = "Ready";
        if (1 < 2) {
          document.getElementById("status").innerHTML = "<b>Loaded</b>";
        }
      </script>
    </body></html>
    """
    render_html_into_webview(stubs, vm, tree, wv_node, recv, "https://example.test/form", html, ViewNode)

    ids = {c.vid for c in wv_node.children}
    assert "wv_btn_secret_btn" not in ids
    assert "wv_inp_hidden_inp" not in ids
    assert "wv_img_hero" in ids
    assert "wv_sel_role" in ids
    assert wv_node.find("wv_el_status").text == "Loaded"
    assert wv_node.props["wv_dom_inputs"]["role"] == "admin"
    # Select-Option durchschalten
    sel_node = wv_node.find("wv_sel_role")
    sel_node.on_click()
    assert wv_node.props["wv_dom_inputs"]["role"] == "user"

    # Statement-faehiges JS inkl. let, JSON.stringify, if/else, DOM-Value & @JavascriptInterface
    js = """
    let x = JSON.stringify("ok");
    let chosen = document.querySelector("#role").value;
    if (chosen === "user") {
        document.getElementById("status").textContent = "UserActive";
    } else {
        document.getElementById("status").textContent = "Other";
    }
    return window.AndroidBridge.echo(chosen);
    """
    rv = eval_webview_js(stubs, vm, tree, wv_node, recv, js)
    assert rv == "user"
    assert wv_node.find("wv_el_status").text == "UserActive"

    # Playwright Fallback sauber (kein Crash falls Playwright fehlt)
    pw_res = PlaywrightWebViewBackend.render_html("<p>x</p>")
    if not PlaywrightWebViewBackend.is_available():
        assert pw_res is None


def test_ap12_2_rn_turbomodules_autopump_compose_widgets_and_flutter_surface():
    # 1) TurboModuleRouter: AsyncStorage, Linking, PermissionsAndroid + Hermes auto_pump_timers
    vm = DalvikVM()
    stubs = AndroidStubs(vm=vm)
    vm.runtime = stubs
    router = TurboModuleRouter(vm=vm, stubs=stubs)

    router.call("AsyncStorage", "setItem", ["session", "jwt-xyz"])
    assert router.call("AsyncStorage", "getItem", ["session"]) == "jwt-xyz"
    assert stubs._prefs["__rn_async_storage__"]["session"] == "jwt-xyz"
    assert router.call("Linking", "openURL", ["app://profile"]) is True
    assert router.opened_urls == ["app://profile"]
    assert router.call("PermissionsAndroid", "request", ["android.permission.CAMERA"]) == "granted"
    router.call("AsyncStorage", "removeItem", ["session"])
    assert router.call("AsyncStorage", "getItem", ["session"]) is None

    # Auto-pump timer loop test (HermesHostClient mock-free without subprocess)
    cli = HermesHostClient.__new__(HermesHostClient)
    cli.acks = []
    cli.done = False
    cli.timed_out = False
    sent = []
    cli._send = lambda obj: sent.append(obj)
    cli.pump_until = lambda pred, max_lines=10000: cli.acks.append({"m": "ack"}) or True
    pumped = cli.auto_pump_timers(max_ticks=3, step_ms=250)
    assert pumped["ticks"] == 3 and pumped["advanced_ms"] == 750.0
    assert len(sent) == 3 and all(m["m"] == "advance_time" for m in sent)

    # 2) Compose Checkbox/Switch onCheckedChange + BoxWithConstraints
    sm_c = """
.class public LOnChkFn;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public invoke(Ljava/lang/Object;)Ljava/lang/Object;
    .locals 1
    sput-object p1, LOnChkFn;->last:Ljava/lang/Object;
    const/4 v0, 0x0
    return-object v0
.end method

.class public LBoxContent;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public invoke(Ljava/lang/Object;Ljava/lang/Object;Ljava/lang/Object;)Ljava/lang/Object;
    .locals 1
    invoke-interface {p1}, Landroidx/compose/foundation/layout/BoxWithConstraintsScope;->getMaxWidth-D9Ej5fM()F
    move-result v0
    sput v0, LBoxContent;->maxW:F
    const/4 v0, 0x0
    return-object v0
.end method
"""
    for chunk in sm_c.split("\n.class "):
        chunk = chunk.strip()
        if chunk:
            load_into(vm, chunk if chunk.startswith(".class ") else ".class " + chunk)

    tree = install_view_stubs(stubs)
    root = ViewNode("FrameLayout", vid="croot", props={"w": 420, "h": 900})
    tree.set_root(root)
    chk_fn = JObject("LOnChkFn;", {})
    box_fn = JObject("LBoxContent;", {})

    def _chook(cls, name, sig, args):
        for hk in list(vm._method_hooks):
            ok, rv = hk(cls, cls, name, sig, args, True, vm)
            if ok:
                return rv
        raise AssertionError(f"unhandled {cls}->{name}{sig}")

    _chook(
        "Landroidx/compose/material3/CheckboxKt;",
        "Checkbox",
        "(ZLkotlin/jvm/functions/Function1;Landroidx/compose/ui/Modifier;ZLandroidx/compose/material3/CheckboxColors;Landroidx/compose/foundation/interaction/MutableInteractionSource;Landroidx/compose/runtime/Composer;II)V",
        (0, chk_fn, None, 1, None, None, None, 0, 0),
    )
    chk_nd = next(n for n in tree.nodes() if n.cls == "CheckBox")
    assert chk_nd.props["checked"] is False
    chk_nd.on_click()
    assert chk_nd.props["checked"] is True
    assert vm.statics["LOnChkFn;"]["last"].fields["value"] == 1

    _chook(
        "Landroidx/compose/foundation/layout/BoxWithConstraintsKt;",
        "BoxWithConstraints",
        "(Landroidx/compose/ui/Modifier;Landroidx/compose/ui/Alignment;ZLkotlin/jvm/functions/Function3;Landroidx/compose/runtime/Composer;II)V",
        (None, None, 0, box_fn, None, 0, 0),
    )
    assert float(vm.statics["LBoxContent;"]["maxW"]) == 420.0

    # 3) GLES / Vulkan / ANativeWindow Frame Bridge -> ViewTree._gles_last_png + FlutterView
    tree2 = install_view_stubs(stubs)
    fl = ViewNode("FlutterView", vid="flutter_main")
    tree2.set_root(fl)
    class _FakeEng:
        _stubs = stubs
    gs = GlesBridgeState(eng=_FakeEng(), host=None, stubs=stubs)
    gs.backend_kind = "soft_vk"
    fake_png = b"\x89PNG\r\n\x1a\nFAKE"
    _publish_frame_to_view_tree(gs, fake_png, 380, 800)
    assert tree2._gles_last_png == fake_png
    assert tree2._vulkan_last_png == fake_png
    assert fl.props["native_frame_png"] == fake_png
