# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4f: R8-Realm, EncryptedSharedPreferences, Picasso, Coil & Button-Text-Mutation abgeklemmt."""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.java.crypto_billing_g11 import install_g11_stubs
from core.java.dalvik import DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.engine_stubs_g14 import attach_g14_vm_hook, install_g14_stubs
from core.java.layout_inflater import parse_layout_xml
from core.java.objects import JObject, JString
from core.java.view_tree import ViewTree, install_view_stubs


def test_button_text_never_mutated_by_inflater_or_painter():
    xml = """<LinearLayout xmlns:android="http://schemas.android.com/apk/res/android" android:orientation="vertical">
    <TextView android:id="@+id/title" android:text="Card Title" />
    <Button android:id="@+id/btn_empty" />
</LinearLayout>"""
    root = parse_layout_xml(xml)
    assert root is not None
    btn = root.find("btn_empty")
    assert btn is not None
    assert (btn.text or "") == ""

    # ViewTree.paint() darf keinen Platzhaltertext "Button" rendern
    from core.java.surface import SceneGraphSurface

    root.bounds = (0, 0, 380, 200)
    btn.bounds = (10, 40, 200, 44)
    tree = ViewTree()
    tree.root = root
    cmds = SceneGraphSurface(tree).paint()
    rendered_texts = [c.get("text") for c in cmds if c.get("op") == "text"]
    assert "Button" not in rendered_texts


def test_realm_encrypted_prefs_picasso_and_coil_hooks_are_disconnected():
    vm = DalvikVM()
    vm.hook_gate_enabled = False  # Selbst ohne Schranke duerfen die abgeklemmten Fakes nicht feuern!
    stubs = AndroidStubs(vm=vm)
    vm._stubs_ref = stubs
    tree = install_view_stubs(stubs)
    install_g14_stubs(stubs)
    install_g11_stubs(stubs)
    attach_g14_vm_hook(stubs, vm)

    def _dispatch_hooks(cls: str, name: str, sig: str, args: list, static: bool) -> bool:
        for h in getattr(vm, "_method_hooks", ()):
            hit, _ = h(cls, cls, name, sig, args, static, vm)
            if hit:
                return True
        ok, _ = stubs.resolve(cls, name, sig, args, static)
        return bool(ok)

    # Realm R8 / internal
    assert not _dispatch_hooks("Lio/realm/internal/m;", "b", "()V", [JObject("Lio/realm/internal/m;")], False)
    assert not _dispatch_hooks("Lio/realm/Realm;", "getDefaultInstance", "()Lio/realm/Realm;", [], True)
    assert not _dispatch_hooks("Lio/realm/RealmQuery;", "findAll", "()Lio/realm/RealmResults;", [JObject("Lio/realm/RealmQuery;")], False)

    # EncryptedSharedPreferences & MasterKey
    ctx = JObject("Landroid/content/Context;")
    mk = JObject("Landroidx/security/crypto/MasterKey;")
    assert not _dispatch_hooks(
        "Landroidx/security/crypto/EncryptedSharedPreferences;",
        "create",
        "(Landroid/content/Context;Ljava/lang/String;Landroidx/security/crypto/MasterKey;Landroidx/security/crypto/EncryptedSharedPreferences$PrefKeyEncryptionScheme;Landroidx/security/crypto/EncryptedSharedPreferences$PrefValueEncryptionScheme;)Landroid/content/SharedPreferences;",
        [ctx, JString("sec"), mk, None, None],
        True,
    )
    assert not _dispatch_hooks("Landroidx/security/crypto/MasterKeys;", "getOrCreate", "(Landroid/security/keystore/KeyGenParameterSpec;)Ljava/lang/String;", [None], True)

    # Picasso
    assert not _dispatch_hooks("Lcom/squareup/picasso/Utils$1;", "handleMessage", "(Landroid/os/Message;)V", [JObject("Lcom/squareup/picasso/Utils$1;"), None], False)
    assert not _dispatch_hooks("Lcom/squareup/picasso/Picasso;", "load", "(Ljava/lang/String;)Lcom/squareup/picasso/RequestCreator;", [JObject("Lcom/squareup/picasso/Picasso;"), JString("https://example.com/a.png")], False)
    assert not _dispatch_hooks("Lcom/squareup/picasso/RequestCreator;", "into", "(Landroid/widget/ImageView;)V", [JObject("Lcom/squareup/picasso/RequestCreator;"), JObject("Landroid/widget/ImageView;")], False)

    # Coil
    assert not _dispatch_hooks("Lcoil/request/ImageRequest$Builder;", "data", "(Ljava/lang/Object;)Lcoil/request/ImageRequest$Builder;", [JObject("Lcoil/request/ImageRequest$Builder;"), JString("https://example.com/b.png")], False)
    assert not _dispatch_hooks("Lcoil/compose/AsyncImageKt;", "AsyncImage", "(Ljava/lang/Object;Ljava/lang/String;Landroidx/compose/ui/Modifier;)V", [JString("https://example.com/b.png"), JString("d"), None], True)
    assert not _dispatch_hooks("Lcoil/compose/SingletonAsyncImagePainterKt;", "rememberAsyncImagePainter", "(Ljava/lang/Object;)Lcoil/compose/AsyncImagePainter;", [JString("https://example.com/b.png")], True)

    # Kein zielspezifischer URL-Rewrite mehr
    vt_src = open(os.path.join(_ROOT, "core", "java", "view_tree.py"), encoding="utf-8").read()
    assert "/thumb/userpic/l/images/profile_pic.png" not in vt_src
