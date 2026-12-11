# -*- coding: utf-8 -*-
"""Block 11 Verification: Dalvik Semantics (DEX try/catch, invoke-custom, clinit, Field),
Silent-Stall Fixes (Splash-Clock, NetCallback, Task, DataStore, ActivityResult) & UI/AXML/Input."""
from __future__ import annotations

import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.java.axml_parser import parse_arsc, parse_axml
from core.java.dalvik import DalvikVM, MethodDef
from core.java.dex import DexFile
from core.java.dex_code import decode_code
from core.java.dex_loader import AndroidStubs
from core.java.engine_stubs_g14 import install_g14_stubs
from core.java.lifecycle import LifecycleRunner
from core.java.objects import JArray, JObject, JString
from core.java.sdk_breadth_g15 import install_g15_stubs
from core.java.smali import load_into
from core.java.sqlite_prefs_bridge import install_sqlite_and_prefs_grundset
from core.java.surface import SceneGraphSurface, key as surface_key
from core.java.view_breadth_g16 import install_g16_stubs
from core.java.view_tree import ViewNode, ViewTree, install_view_stubs


def _load_multi(vm, sm: str) -> None:
    for chunk in sm.split("\n.class "):
        chunk = chunk.strip()
        if not chunk:
            continue
        if not chunk.startswith(".class "):
            chunk = ".class " + chunk
        load_into(vm, chunk)


def _make_str_pool_utf8(strs):
    blob = bytearray()
    offs = []
    for s in strs:
        offs.append(len(blob))
        enc = s.encode("utf-8")
        blob.append(len(s))
        blob.append(len(enc))
        blob.extend(enc)
        blob.append(0)
    while len(blob) % 4:
        blob.append(0)
    hdr_sz = 28
    strings_start = hdr_sz + len(offs) * 4
    chunk_sz = strings_start + len(blob)
    out = bytearray(struct.pack("<HHI5I", 0x0001, hdr_sz, chunk_sz, len(strs), 0, 0x0100, strings_start, 0))
    for o in offs:
        out.extend(struct.pack("<I", o))
    out.extend(blob)
    return bytes(out)


def test_ap11_1_dex_try_catch_invoke_custom_super_clinit_and_field_boxing():
    # 1) Binary DEX try/catch in DexFile.code_item + decode_code
    buf = bytearray(0x200)
    # string_ids: 0 -> "Ljava/lang/RuntimeException;", 1 -> "foo", 2 -> "()I", 3 -> "LTest;"
    # type_ids @ 0x70: 0 -> str 0, 1 -> str 3
    # Minimal mock DexFile-ähnliches Objekt ueber DexFile.__new__ zum Testen von code_item + decode_code:
    # insns: const/4 v0, 0x7 (0x7012); throw v0 (0x0027); move-exception v0 (0x000d); const/4 v0, 0x5 (0x5012); return v0 (0x000f)
    insns_u16 = [0x7012, 0x0027, 0x000D, 0x5012, 0x000F]
    ci_off = 0x40
    # try_item: start=0, count=2, handler_off=1 (nach encoded_catch_handler_list size=1)
    # encoded_catch_handler_list: uleb128(1)=0x01, sleb128(-1)=0x7f (0 typed + catch_all @ unit 2 -> uleb128(2)=0x02)
    ci_hdr = struct.pack("<HHHHII", 2, 0, 0, 1, 0, len(insns_u16))
    insns_bytes = struct.pack("<%dH" % len(insns_u16), *insns_u16)
    pad = b"\x00\x00"  # insns_size=5 odd -> 2-byte alignment
    try_item = struct.pack("<IHH", 0, 2, 1)
    handlers_list = bytes([0x01, 0x00, 0x02])
    payload = ci_hdr + insns_bytes + pad + try_item + handlers_list
    buf[ci_off:ci_off + len(payload)] = payload

    class _FakeDex:
        data = bytes(buf)
        def type(self, idx):
            return "Ljava/lang/RuntimeException;" if idx == 0 else "LTest;"
        def string(self, idx):
            return ""
        def field(self, idx):
            return ("LTest;", "f", "I")
        def method(self, idx):
            return ("LTest;", "m", "()I")

    _FakeDex._sleb128 = staticmethod(lambda d, o: (0, o))
    ci = DexFile.code_item(_FakeDex(), ci_off)
    assert len(ci["tries"]) == 1
    md_tc = decode_code(_FakeDex(), ci, "LTest;", "f", "()I", 0x8)
    assert len(md_tc.handlers) == 1
    vm = DalvikVM()
    vm.register(md_tc)
    assert vm.invoke("LTest;", "f", "()I", []) == 5

    # 2) invoke-custom (LambdaMetafactory & StringConcatFactory) + const-method-handle/type + superclass <clinit>
    sm = """
.class public LBaseInit;
.super Ljava/lang/Object;
.method static constructor <clinit>()V
    .locals 1
    const/16 v0, 0x64
    sput v0, LBaseInit;->val:I
    return-void
.end method

.class public LChildInit;
.super LBaseInit;
.method static constructor <clinit>()V
    .locals 2
    sget v0, LBaseInit;->val:I
    add-int/lit8 v1, v0, 0x17
    sput v1, LChildInit;->childVal:I
    return-void
.end method
.method public static readChild()I
    .locals 1
    sget v0, LChildInit;->childVal:I
    return v0
.end method
.method public static targetFn(II)I
    .locals 1
    add-int v0, p0, p1
    return v0
.end method
.method public static testLambda()I
    .locals 3
    const/16 v0, 0x1e
    invoke-custom {v0}, call_site_0("apply", (I)LIface;, (I)I, LChildInit;->targetFn(II)I, (I)I)@Ljava/lang/invoke/LambdaMetafactory;->metafactory()Ljava/lang/invoke/CallSite;
    move-result-object v1
    const/16 v2, 0xc
    invoke-interface {v1, v2}, LIface;->apply(I)I
    move-result v0
    return v0
.end method
.method public static testConcat()Ljava/lang/String;
    .locals 2
    const/16 v0, 0x2a
    invoke-custom {v0}, call_site_1("makeConcatWithConstants", (I)Ljava/lang/String;, "val=\u0001!")@Ljava/lang/invoke/StringConcatFactory;->makeConcatWithConstants()Ljava/lang/invoke/CallSite;
    move-result-object v1
    return-object v1
.end method
.method public static testHandle()Ljava/lang/invoke/MethodHandle;
    .locals 1
    const-method-handle v0, LChildInit;->readChild()I
    return-object v0
.end method
"""
    vm2 = DalvikVM()
    _load_multi(vm2, sm)
    assert vm2.invoke("LChildInit;", "readChild", "()I", []) == 123
    assert vm2.invoke("LChildInit;", "testLambda", "()I", []) == 42
    cs = vm2.invoke("LChildInit;", "testConcat", "()Ljava/lang/String;", [])
    assert isinstance(cs, JString) and cs.text == "val=42!"
    mh = vm2.invoke("LChildInit;", "testHandle", "()Ljava/lang/invoke/MethodHandle;", [])
    assert isinstance(mh, JObject) and mh.cls == "Ljava/lang/invoke/MethodHandle;"

    # 3) Field reflection primitive getters/setters + boxing/unboxing
    stubs = AndroidStubs(vm=vm2)
    vm2.runtime = stubs
    cls_obj = JObject("Ljava/lang/Class;", {"name": "LBoxBean;"})
    f_score = stubs.resolve("Ljava/lang/Class;", "getDeclaredField", "(Ljava/lang/String;)Ljava/lang/reflect/Field;", (cls_obj, JString("score")), False)[1]
    f_flag = stubs.resolve("Ljava/lang/Class;", "getDeclaredField", "(Ljava/lang/String;)Ljava/lang/reflect/Field;", (cls_obj, JString("ok")), False)[1]
    f_flt = stubs.resolve("Ljava/lang/Class;", "getDeclaredField", "(Ljava/lang/String;)Ljava/lang/reflect/Field;", (cls_obj, JString("ratio")), False)[1]
    bean = JObject("LBoxBean;", {"score": 0, "ok": 0, "ratio": 0.0})
    stubs.resolve("Ljava/lang/reflect/Field;", "set", "(Ljava/lang/Object;Ljava/lang/Object;)V", (f_score, bean, JObject("Ljava/lang/Integer;", {"value": 99})), False)
    assert bean.fields["score"] == 99
    boxed = stubs.resolve("Ljava/lang/reflect/Field;", "get", "(Ljava/lang/Object;)Ljava/lang/Object;", (f_score, bean), False)[1]
    assert isinstance(boxed, JObject) and boxed.cls == "Ljava/lang/Integer;" and boxed.fields["value"] == 99
    stubs.resolve("Ljava/lang/reflect/Field;", "setBoolean", "(Ljava/lang/Object;Z)V", (f_flag, bean, 1), False)
    assert stubs.resolve("Ljava/lang/reflect/Field;", "getBoolean", "(Ljava/lang/Object;)Z", (f_flag, bean), False)[1] == 1
    stubs.resolve("Ljava/lang/reflect/Field;", "setFloat", "(Ljava/lang/Object;F)V", (f_flt, bean, 2.5), False)
    assert stubs.resolve("Ljava/lang/reflect/Field;", "getFloat", "(Ljava/lang/Object;)F", (f_flt, bean), False)[1] == 2.5


def test_ap11_2_silent_stalls_splash_netcb_task_datastore_and_results():
    sm = """
.class public LNetCb;
.super Landroid/net/ConnectivityManager$NetworkCallback;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Landroid/net/ConnectivityManager$NetworkCallback;-><init>()V
    return-void
.end method
.method public onAvailable(Landroid/net/Network;)V
    .locals 1
    const/4 v0, 0x1
    sput v0, LNetCb;->available:I
    return-void
.end method

.class public LTaskCb;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public onComplete(Lcom/google/android/gms/tasks/Task;)V
    .locals 2
    invoke-virtual {p1}, Lcom/google/android/gms/tasks/Task;->getResult()Ljava/lang/Object;
    move-result-object v0
    sput-object v0, LTaskCb;->res:Ljava/lang/Object;
    return-void
.end method

.class public LSplashRun;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public run()V
    .locals 1
    const/16 v0, 0x4d
    sput v0, LSplashRun;->fired:I
    return-void
.end method

.class public LCallerAct;
.super Landroid/app/Activity;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Landroid/app/Activity;-><init>()V
    return-void
.end method
.method public onActivityResult(IILandroid/content/Intent;)V
    .locals 0
    sput p1, LCallerAct;->req:I
    sput p2, LCallerAct;->res:I
    return-void
.end method

.class public LMyContract;
.super Landroidx/activity/result/contract/ActivityResultContract;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Landroidx/activity/result/contract/ActivityResultContract;-><init>()V
    return-void
.end method
.method public parseResult(ILandroid/content/Intent;)Ljava/lang/Object;
    .locals 1
    const-string v0, "parsed-ok"
    return-object v0
.end method

.class public LMyArcCb;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public onActivityResult(Ljava/lang/Object;)V
    .locals 0
    sput-object p1, LMyArcCb;->got:Ljava/lang/Object;
    return-void
.end method

.class public LDsDriver;
.super Ljava/lang/Object;
.method public static putToken(Landroidx/datastore/preferences/core/MutablePreferences;Ljava/lang/String;Ljava/lang/String;)V
    .locals 1
    invoke-static {p1}, Landroidx/datastore/preferences/core/PreferencesKeys;->stringKey(Ljava/lang/String;)Landroidx/datastore/preferences/core/Preferences$Key;
    move-result-object v0
    invoke-virtual {p0, v0, p2}, Landroidx/datastore/preferences/core/MutablePreferences;->set(Landroidx/datastore/preferences/core/Preferences$Key;Ljava/lang/Object;)V
    return-void
.end method
"""
    vm = DalvikVM()
    _load_multi(vm, sm)
    stubs = AndroidStubs(vm=vm)
    vm.runtime = stubs
    install_g15_stubs(stubs)
    tree = install_view_stubs(stubs)
    install_sqlite_and_prefs_grundset(stubs)

    # 1) ConnectivityManager.registerDefaultNetworkCallback -> onAvailable sofort
    cm = JObject("Landroid/net/ConnectivityManager;", {})
    ncb = JObject("LNetCb;", {})
    stubs.resolve("Landroid/net/ConnectivityManager;", "registerDefaultNetworkCallback", "(Landroid/net/ConnectivityManager$NetworkCallback;)V", (cm, ncb), False)
    assert vm.statics["LNetCb;"]["available"] == 1

    # 2) Task.addOnCompleteListener -> onComplete sofort
    task = JObject("Lcom/google/android/gms/tasks/Task;", {"$done": True, "$res": JString("tok-123")})
    tcb = JObject("LTaskCb;", {})
    stubs.resolve("Lcom/google/android/gms/tasks/Task;", "addOnCompleteListener", "(Lcom/google/android/gms/tasks/OnCompleteListener;)Lcom/google/android/gms/tasks/Task;", (task, tcb), False)
    assert isinstance(vm.statics["LTaskCb;"]["res"], JString) and vm.statics["LTaskCb;"]["res"].text == "tok-123"

    # 3) Splash Handler.postDelayed(2000ms) -> bounded clock advance feuert SplashRun!
    stubs._clock_ms = 0
    stubs._current_activity = JObject("LCallerAct;", {})
    sr = JObject("Landroid/os/Handler$MessageDispatchRunnable;", {"_orig_delay_ms": 2000, "_due_ms": 2000})
    sr_run = JObject("LSplashRun;", {})
    # Handler$MessageDispatchRunnable ruft run() ueber Methode -> nehmen direkt LSplashRun mit MsgDispatch-Feldern oder Handler.postDelayed
    hnd = JObject("Landroid/os/Handler;", {})
    stubs.resolve("Landroid/os/Handler;", "postDelayed", "(Ljava/lang/Runnable;J)Z", (hnd, sr_run, 2000), False)
    # Markiere als MessageDispatchRunnable-Aequivalent (postDelayed setzt _orig_delay_ms/_due_ms nur falls Handler-Wrapper):
    for qit in stubs.pending_runnables:
        qit.cls = "Landroid/os/Handler$MessageDispatchRunnable;"
        qit.fields["_orig_delay_ms"] = 2000
    # Delegate run() on MessageDispatchRunnable -> LSplashRun.run:
    vm.registry[("Landroid/os/Handler$MessageDispatchRunnable;", "run", "()V")] = vm.registry[("LSplashRun;", "run", "()V")]
    runner = LifecycleRunner(vm, stubs)
    runner._drain_runnables()
    assert vm.statics["LSplashRun;"]["fired"] == 0x4D

    # 4) DataStore Persistence ueber _prefs["__datastore__"]
    mp = JObject("Landroidx/datastore/preferences/core/MutablePreferences;", {"$prefs": stubs._prefs["__datastore__"]})
    vm.invoke("LDsDriver;", "putToken", "(Landroidx/datastore/preferences/core/MutablePreferences;Ljava/lang/String;Ljava/lang/String;)V", [mp, JString("token"), JString("abc")])
    assert stubs._prefs["__datastore__"]["token"].text == "abc"

    # 5) startActivityForResult -> setResult -> finish -> onActivityResult
    caller = JObject("LCallerAct;", {})
    stubs._current_activity = caller
    stubs.resolve("Landroid/app/Activity;", "startActivityForResult", "(Landroid/content/Intent;I)V", (caller, JObject("Landroid/content/Intent;", {}), 42), False)
    sub_act = JObject("Landroid/app/Activity;", {})
    stubs._current_activity = sub_act
    stubs.resolve("Landroid/app/Activity;", "setResult", "(ILandroid/content/Intent;)V", (sub_act, -1, JObject("Landroid/content/Intent;", {})), False)
    stubs.resolve("Landroid/app/Activity;", "finish", "()V", (sub_act,), False)
    runner._pending_nav_target = None
    runner.navigate_to_pending()
    assert vm.statics["LCallerAct;"]["req"] == 42 and vm.statics["LCallerAct;"]["res"] == -1

    # 6) ActivityResultContract.parseResult -> ActivityResultCallback
    contract = JObject("LMyContract;", {})
    acb = JObject("LMyArcCb;", {})
    launcher = stubs.resolve("Landroidx/activity/ComponentActivity;", "registerForActivityResult",
                             "(Landroidx/activity/result/contract/ActivityResultContract;Landroidx/activity/result/ActivityResultCallback;)Landroidx/activity/result/ActivityResultLauncher;",
                             (caller, contract, acb), False)[1]
    stubs.resolve("Landroidx/activity/result/ActivityResultLauncher;", "launch", "(Ljava/lang/Object;)V", (launcher, None), False)
    assert isinstance(vm.statics["LMyArcCb;"]["got"], JString) and vm.statics["LMyArcCb;"]["got"].text == "parsed-ok"


def test_ap11_3_axml_arsc_constraintlayout_dialog_backstack_widgets_and_surface():
    # 1) Binary AXML parsing
    spool = _make_str_pool_utf8(["http://schemas.android.com/apk/res/android", "LinearLayout", "TextView", "text", "HelloBinary"])
    # StartNamespace(0x0100), StartElement LinearLayout(1), StartElement TextView(2) with attr text="HelloBinary", EndElement x2
    ns_chunk = struct.pack("<HHIII", 0x0100, 16, 24, 0, 0) + struct.pack("<II", 0, 0)
    # Use local helper with exact ResXMLTree_node header (16 bytes: type, hdr_sz=16, sz, line, comment=-1)
    def _node_chunk(ctype, payload):
        sz = 16 + len(payload)
        return struct.pack("<HHIII", ctype, 16, sz, 1, 0xFFFFFFFF) + payload
    c_ll_start = _node_chunk(0x0102, struct.pack("<IIHHHHHH", 0xFFFFFFFF, 1, 20, 20, 0, 0, 0, 0))
    c_tv_start = _node_chunk(0x0102, struct.pack("<IIHHHHHH", 0xFFFFFFFF, 2, 20, 20, 1, 0, 0, 0) +
                             struct.pack("<IIIHBBI", 0, 3, 4, 8, 0, 0x03, 4))
    c_tv_end = _node_chunk(0x0103, struct.pack("<II", 0xFFFFFFFF, 2))
    c_ll_end = _node_chunk(0x0103, struct.pack("<II", 0xFFFFFFFF, 1))
    body = spool + c_ll_start + c_tv_start + c_tv_end + c_ll_end
    axml = struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body
    el = parse_axml(axml)
    assert el is not None and el.tag == "LinearLayout"
    assert len(list(el)) == 1 and list(el)[0].get("{http://schemas.android.com/apk/res/android}text") == "HelloBinary"

    # Empty/valid ARSC header smoke check
    assert parse_arsc(b"\x00" * 16)["id_to_name"] == {}

    # 2) ConstraintLayout iterative solver with Barrier + bias + non-adjacent
    tree = ViewTree(width=1000, height=1600)
    cl = ViewNode("ConstraintLayout", vid="root_cl")
    b1 = ViewNode("TextView", vid="left1", text="Short", props={"$cl_start_parent": True, "$cl_top_parent": True, "w": 120})
    b2 = ViewNode("TextView", vid="left2", text="WiderView", props={"$cl_start_parent": True, "$cl_top_to_bot": "left1", "w": 260})
    bar = ViewNode("Barrier", vid="bar_end", visible=True, props={"$cl_barrier_dir": "end", "$cl_barrier_ids": ["left1", "left2"]})
    rhs = ViewNode("TextView", vid="rhs", text="RightOfBarrier", props={"$cl_start_to_end": "bar_end", "$cl_top_parent": True, "$cl_bot_parent": True, "$cl_v_bias": 0.5, "w": 200})
    cl.add(b1); cl.add(b2); cl.add(bar); cl.add(rhs)
    tree.set_root(cl)
    tree.ensure_layout()
    assert rhs.bounds[0] >= 260  # rechts von left2 dank Barrier!
    assert rhs.bounds[1] > 100   # vertical centered bias=0.5!

    # 3) DialogFragment show/dismiss, FragmentManager back-stack, TextWatcher 3-phase, OnLongClick/OnEditorAction, surface.key
    sm_ui = """
.class public LMyTw;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public beforeTextChanged(Ljava/lang/CharSequence;III)V
    .locals 1
    const/4 v0, 0x1
    sput v0, LMyTw;->before:I
    return-void
.end method
.method public onTextChanged(Ljava/lang/CharSequence;III)V
    .locals 1
    const/4 v0, 0x1
    sput v0, LMyTw;->on:I
    return-void
.end method
.method public afterTextChanged(Landroid/text/Editable;)V
    .locals 1
    const/4 v0, 0x1
    sput v0, LMyTw;->after:I
    return-void
.end method

.class public LMyEa;
.super Ljava/lang/Object;
.method public <init>()V
    .locals 0
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
.method public onEditorAction(Landroid/widget/TextView;ILandroid/view/KeyEvent;)Z
    .locals 1
    sput p2, LMyEa;->action:I
    const/4 v0, 0x1
    return v0
.end method
"""
    vm = DalvikVM()
    _load_multi(vm, sm_ui)
    stubs = AndroidStubs(vm=vm)
    vm.runtime = stubs
    tree = install_view_stubs(stubs)
    tree.set_root(cl)
    install_g14_stubs(stubs)
    install_g16_stubs(stubs)

    # DialogFragment mount & dismiss + FragmentManager BackStack + TextWatcher/EditorAction (ueber VM-_method_hooks!)
    def _vh(cls, name, sig, args):
        rcls = args[0].cls if (args and isinstance(args[0], JObject)) else cls
        for hk in list(vm._method_hooks):
            ok, rv = hk(rcls, cls, name, sig, args, False, vm)
            if ok:
                return rv
        raise AssertionError(f"hook did not handle {cls}->{name}{sig}")

    act = JObject("Landroidx/fragment/app/FragmentActivity;", {})
    stubs._current_activity = act
    fm = _vh("Landroidx/fragment/app/FragmentActivity;", "getSupportFragmentManager", "()Landroidx/fragment/app/FragmentManager;", (act,))
    dlg = JObject("Landroidx/fragment/app/DialogFragment;", {})
    _vh("Landroidx/fragment/app/DialogFragment;", "show", "(Landroidx/fragment/app/FragmentManager;Ljava/lang/String;)V", (dlg, fm, JString("d1")))
    assert any(c.props.get("role") == "dialog" and c.props.get("$dlg") is dlg for c in tree.root.children)
    _vh("Landroidx/fragment/app/DialogFragment;", "dismiss", "()V", (dlg,))
    assert not any(c.props.get("role") == "dialog" and c.props.get("$dlg") is dlg for c in tree.root.children)

    # FragmentManager BackStack
    cont = ViewNode("FrameLayout", vid="frag_host")
    cont.add(ViewNode("TextView", vid="initial_tv", text="Initial"))
    tree.root.add(cont)
    ft = _vh("Landroidx/fragment/app/FragmentManager;", "beginTransaction", "()Landroidx/fragment/app/FragmentTransaction;", (fm,))
    frag2 = JObject("Landroidx/fragment/app/Fragment;", {})
    _vh("Landroidx/fragment/app/FragmentTransaction;", "replace", "(ILandroidx/fragment/app/Fragment;)Landroidx/fragment/app/FragmentTransaction;", (ft, "frag_host", frag2))
    _vh("Landroidx/fragment/app/FragmentTransaction;", "addToBackStack", "(Ljava/lang/String;)Landroidx/fragment/app/FragmentTransaction;", (ft, JString("s1")))
    _vh("Landroidx/fragment/app/FragmentTransaction;", "commitNow", "()V", (ft,))
    assert _vh("Landroidx/fragment/app/FragmentManager;", "getBackStackEntryCount", "()I", (fm,)) == 1
    _vh("Landroidx/fragment/app/FragmentManager;", "popBackStackImmediate", "()Z", (fm,))
    assert any(c.vid == "initial_tv" for c in cont.children)

    # EditText + TextWatcher + OnEditorActionListener + surface.key
    et_node = ViewNode("EditText", vid="et_in", text="")
    tree.root.add(et_node)
    et_obj = JObject("Landroid/widget/EditText;", {"$view": et_node})
    tw = JObject("LMyTw;", {})
    ea = JObject("LMyEa;", {})
    _vh("Landroid/widget/TextView;", "addTextChangedListener", "(Landroid/text/TextWatcher;)V", (et_obj, tw))
    _vh("Landroid/widget/TextView;", "setOnEditorActionListener", "(Landroid/widget/TextView$OnEditorActionListener;)V", (et_obj, ea))
    surf = SceneGraphSurface(tree, vm=vm, activity=act)
    assert surface_key(surf, "Hi")["handled"] is True
    assert et_node.text == "Hi"
    assert vm.statics["LMyTw;"]["before"] == 1 and vm.statics["LMyTw;"]["on"] == 1 and vm.statics["LMyTw;"]["after"] == 1
    assert surface_key(surf, "\n")["handled"] is True
    assert vm.statics["LMyEa;"]["action"] == 6

    # ListView item materialization & ViewStub.inflate
    lv_node = ViewNode("ListView", vid="lv1")
    tree.root.add(lv_node)
    lv_obj = JObject("Landroid/widget/ListView;", {"$view": lv_node})
    adp = JObject("Landroid/widget/ArrayAdapter;", {"_items": [JString("Alpha"), JString("Beta")]})
    stubs.resolve("Landroid/widget/ListView;", "setAdapter", "(Landroid/widget/ListAdapter;)V", (lv_obj, adp), False)
    assert [c.text for c in lv_node.children] == ["Alpha", "Beta"]

    vs_node = ViewNode("ViewStub", vid="vs1", props={"viewstub_inflated_id": "vs_done"})
    tree.root.add(vs_node)
    vs_obj = JObject("Landroid/view/ViewStub;", {"$view": vs_node})
    inf = stubs.resolve("Landroid/view/ViewStub;", "inflate", "()Landroid/view/View;", (vs_obj,), False)[1]
    assert isinstance(inf, JObject) and any(c.vid == "vs_done" for c in tree.root.children)
