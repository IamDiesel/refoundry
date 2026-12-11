# -*- coding: utf-8 -*-
"""Schritt 6.3: Echte Reflection-Annotationen, generische Signaturen, Proxy-Dispatch
und Socket-/SocketFactory-Umgebungsgrenze (ohne okhttp3/retrofit2 Hooks).
"""
from __future__ import annotations

import http.server
import threading
import pytest

from core.java.boundary_trace import BoundaryTraceRecorder, compare_boundary_traces
from core.java.dalvik import DalvikException, DalvikVM
from core.java.dex_loader import AndroidStubs
from core.java.net_recorder import NetLog, NetResponse, ReplayResponder, install_net_stubs
from core.java.seam_config import SeamConfig
from core.java.smali import parse_class, parse_class_annotations


SMALI_CLASSES = {
    "Lretrofit2/http/GET;": """.class public interface abstract annotation Lretrofit2/http/GET;
.super Ljava/lang/Object;
.implements Ljava/lang/annotation/Annotation;

.method public abstract value()Ljava/lang/String;
.end method
""",
    "Lretrofit2/http/Path;": """.class public interface abstract annotation Lretrofit2/http/Path;
.super Ljava/lang/Object;
.implements Ljava/lang/annotation/Annotation;

.method public abstract value()Ljava/lang/String;
.end method
""",
    "Lretrofit2/http/Query;": """.class public interface abstract annotation Lretrofit2/http/Query;
.super Ljava/lang/Object;
.implements Ljava/lang/annotation/Annotation;

.annotation system Ldalvik/annotation/AnnotationDefault;
    value = .subannotation Lretrofit2/http/Query;
        encoded = false
    .end subannotation
.end annotation

.method public abstract encoded()Z
.end method

.method public abstract value()Ljava/lang/String;
.end method
""",
    "Lretrofit2/http/Header;": """.class public interface abstract annotation Lretrofit2/http/Header;
.super Ljava/lang/Object;
.implements Ljava/lang/annotation/Annotation;

.method public abstract value()Ljava/lang/String;
.end method
""",
    "Lretrofit2/Call;": """.class public interface abstract Lretrofit2/Call;
.super Ljava/lang/Object;
""",
    "Lcom/test/UserDto;": """.class public Lcom/test/UserDto;
.super Ljava/lang/Object;

.annotation runtime Lretrofit2/http/GET;
    value = "/marker"
.end annotation
""",
    "Lcom/test/ApiService;": """.class public interface abstract Lcom/test/ApiService;
.super Ljava/lang/Object;

.method public abstract fetchUser(Ljava/lang/String;ILjava/lang/String;)Lretrofit2/Call;
    .param p1    # Ljava/lang/String;
        .annotation runtime Lretrofit2/http/Path;
            value = "id"
        .end annotation
    .end param
    .param p2    # I
        .annotation runtime Lretrofit2/http/Query;
            value = "v"
        .end annotation
    .end param
    .param p3    # Ljava/lang/String;
        .annotation runtime Lretrofit2/http/Header;
            value = "X-Trace"
        .end annotation
    .end param
    .annotation system Ldalvik/annotation/Signature;
        value = {
            "(",
            "Ljava/lang/String;",
            "I",
            "Ljava/lang/String;",
            ")",
            "Lretrofit2/Call<",
            "Lcom/test/UserDto;",
            ">;"
        }
    .end annotation

    .annotation runtime Lretrofit2/http/GET;
        value = "/users/{id}"
    .end annotation
.end method
""",
    "Lcom/test/MiniHttpTransport;": """.class public Lcom/test/MiniHttpTransport;
.super Ljava/lang/Object;

.field public final port:I

.method public constructor <init>(I)V
    .registers 2
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput p1, p0, Lcom/test/MiniHttpTransport;->port:I
    return-void
.end method

.method public executeOverSocket(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    .registers 12
    # p1 = path+query, p2 = headerName, p3 = headerVal
    invoke-static {}, Ljavax/net/SocketFactory;->getDefault()Ljavax/net/SocketFactory;
    move-result-object v0
    invoke-virtual {v0}, Ljavax/net/SocketFactory;->createSocket()Ljava/net/Socket;
    move-result-object v1

    new-instance v2, Ljava/net/InetSocketAddress;
    const-string v3, "127.0.0.1"
    iget v4, p0, Lcom/test/MiniHttpTransport;->port:I
    invoke-direct {v2, v3, v4}, Ljava/net/InetSocketAddress;-><init>(Ljava/lang/String;I)V
    invoke-virtual {v1, v2}, Ljava/net/Socket;->connect(Ljava/net/SocketAddress;)V

    new-instance v5, Ljava/lang/StringBuilder;
    invoke-direct {v5}, Ljava/lang/StringBuilder;-><init>()V
    const-string v6, "GET "
    invoke-virtual {v5, v6}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v5, p1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v6, " HTTP/1.1\\r\\nHost: 127.0.0.1:"
    invoke-virtual {v5, v6}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v5, v4}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    const-string v6, "\\r\\n"
    invoke-virtual {v5, v6}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v5, p2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v6, ": "
    invoke-virtual {v5, v6}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v5, p3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v6, "\\r\\nAuthorization: Bearer real-token\\r\\nConnection: close\\r\\n\\r\\n"
    invoke-virtual {v5, v6}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v5}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v5

    invoke-virtual {v1}, Ljava/net/Socket;->getOutputStream()Ljava/io/OutputStream;
    move-result-object v6
    invoke-virtual {v5}, Ljava/lang/String;->getBytes()[B
    move-result-object v7
    invoke-virtual {v6, v7}, Ljava/io/OutputStream;->write([B)V
    invoke-virtual {v6}, Ljava/io/OutputStream;->flush()V

    new-instance v2, Ljava/io/BufferedReader;
    new-instance v3, Ljava/io/InputStreamReader;
    invoke-virtual {v1}, Ljava/net/Socket;->getInputStream()Ljava/io/InputStream;
    move-result-object v4
    invoke-direct {v3, v4}, Ljava/io/InputStreamReader;-><init>(Ljava/io/InputStream;)V
    invoke-direct {v2, v3}, Ljava/io/BufferedReader;-><init>(Ljava/io/Reader;)V

    const-string v4, ""
    :loop
    invoke-virtual {v2}, Ljava/io/BufferedReader;->readLine()Ljava/lang/String;
    move-result-object v3
    if-eqz v3, :done
    move-object v4, v3
    goto :loop

    :done
    invoke-virtual {v1}, Ljava/net/Socket;->close()V
    return-object v4
.end method
""",
    "Lcom/test/MiniRetrofitHandler;": """.class public Lcom/test/MiniRetrofitHandler;
.super Ljava/lang/Object;
.implements Ljava/lang/reflect/InvocationHandler;

.field public final transport:Lcom/test/MiniHttpTransport;

.method public constructor <init>(Lcom/test/MiniHttpTransport;)V
    .registers 2
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    iput-object p1, p0, Lcom/test/MiniRetrofitHandler;->transport:Lcom/test/MiniHttpTransport;
    return-void
.end method

.method public invoke(Ljava/lang/Object;Ljava/lang/reflect/Method;[Ljava/lang/Object;)Ljava/lang/Object;
    .registers 12
    const-class v0, Lretrofit2/http/GET;
    invoke-virtual {p2, v0}, Ljava/lang/reflect/Method;->getAnnotation(Ljava/lang/Class;)Ljava/lang/annotation/Annotation;
    move-result-object v0
    check-cast v0, Lretrofit2/http/GET;
    invoke-interface {v0}, Lretrofit2/http/GET;->value()Ljava/lang/String;
    move-result-object v1   # "/users/{id}"

    # Generic return type -> Call<UserDto> -> UserDto.class
    invoke-virtual {p2}, Ljava/lang/reflect/Method;->getGenericReturnType()Ljava/lang/reflect/Type;
    move-result-object v2
    check-cast v2, Ljava/lang/reflect/ParameterizedType;
    invoke-interface {v2}, Ljava/lang/reflect/ParameterizedType;->getActualTypeArguments()[Ljava/lang/reflect/Type;
    move-result-object v2
    const/4 v3, 0x0
    aget-object v2, v2, v3
    check-cast v2, Ljava/lang/Class;
    invoke-virtual {v2}, Ljava/lang/Class;->getName()Ljava/lang/String;
    move-result-object v2   # "com.test.UserDto"

    # Parameter annotations
    invoke-virtual {p2}, Ljava/lang/reflect/Method;->getParameterAnnotations()[[Ljava/lang/annotation/Annotation;
    move-result-object v4

    aget-object v5, v4, v3
    aget-object v5, v5, v3
    check-cast v5, Lretrofit2/http/Path;
    invoke-interface {v5}, Lretrofit2/http/Path;->value()Ljava/lang/String;
    move-result-object v5   # "id"

    new-instance v6, Ljava/lang/StringBuilder;
    invoke-direct {v6}, Ljava/lang/StringBuilder;-><init>()V
    const-string v7, "{"
    invoke-virtual {v6, v7}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v6, v5}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v7, "}"
    invoke-virtual {v6, v7}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v6}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v5

    aget-object v6, p3, v3
    invoke-static {v6}, Ljava/lang/String;->valueOf(Ljava/lang/Object;)Ljava/lang/String;
    move-result-object v6
    invoke-virtual {v1, v5, v6}, Ljava/lang/String;->replace(Ljava/lang/CharSequence;Ljava/lang/CharSequence;)Ljava/lang/String;
    move-result-object v1   # "/users/alice"

    const/4 v5, 0x1
    aget-object v6, v4, v5
    aget-object v6, v6, v3
    check-cast v6, Lretrofit2/http/Query;
    invoke-interface {v6}, Lretrofit2/http/Query;->value()Ljava/lang/String;
    move-result-object v7   # "v"
    aget-object v5, p3, v5
    invoke-static {v5}, Ljava/lang/String;->valueOf(Ljava/lang/Object;)Ljava/lang/String;
    move-result-object v5

    new-instance v6, Ljava/lang/StringBuilder;
    invoke-direct {v6}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v6, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v1, "?"
    invoke-virtual {v6, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v6, v7}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v1, "="
    invoke-virtual {v6, v1}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v6, v5}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v6}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v1   # "/users/alice?v=7"

    const/4 v5, 0x2
    aget-object v4, v4, v5
    aget-object v4, v4, v3
    check-cast v4, Lretrofit2/http/Header;
    invoke-interface {v4}, Lretrofit2/http/Header;->value()Ljava/lang/String;
    move-result-object v4   # "X-Trace"
    aget-object v5, p3, v5
    invoke-static {v5}, Ljava/lang/String;->valueOf(Ljava/lang/Object;)Ljava/lang/String;
    move-result-object v5

    iget-object v6, p0, Lcom/test/MiniRetrofitHandler;->transport:Lcom/test/MiniHttpTransport;
    invoke-virtual {v6, v1, v4, v5}, Lcom/test/MiniHttpTransport;->executeOverSocket(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
    move-result-object v0

    new-instance v3, Ljava/lang/StringBuilder;
    invoke-direct {v3}, Ljava/lang/StringBuilder;-><init>()V
    invoke-virtual {v3, v2}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    const-string v4, "|"
    invoke-virtual {v3, v4}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v3, v0}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v3}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v3
    return-object v3
.end method
""",
    "Lcom/test/Caller;": """.class public Lcom/test/Caller;
.super Ljava/lang/Object;

.method public static runLive(I)Ljava/lang/String;
    .registers 6
    new-instance v0, Lcom/test/MiniHttpTransport;
    invoke-direct {v0, p0}, Lcom/test/MiniHttpTransport;-><init>(I)V
    new-instance v1, Lcom/test/MiniRetrofitHandler;
    invoke-direct {v1, v0}, Lcom/test/MiniRetrofitHandler;-><init>(Lcom/test/MiniHttpTransport;)V

    const-class v2, Lcom/test/ApiService;
    invoke-virtual {v2}, Ljava/lang/Class;->getClassLoader()Ljava/lang/ClassLoader;
    move-result-object v3
    const/4 v4, 0x1
    new-array v4, v4, [Ljava/lang/Class;
    const/4 v5, 0x0
    aput-object v2, v4, v5
    invoke-static {v3, v4, v1}, Ljava/lang/reflect/Proxy;->newProxyInstance(Ljava/lang/ClassLoader;[Ljava/lang/Class;Ljava/lang/reflect/InvocationHandler;)Ljava/lang/Object;
    move-result-object v0
    check-cast v0, Lcom/test/ApiService;

    const-string v1, "alice"
    const/4 v2, 0x7
    const-string v3, "req-99"
    invoke-interface {v0, v1, v2, v3}, Lcom/test/ApiService;->fetchUser(Ljava/lang/String;ILjava/lang/String;)Lretrofit2/Call;
    move-result-object v0
    check-cast v0, Ljava/lang/String;
    return-object v0
.end method

.method public static runOfflineSocket(I)Ljava/lang/String;
    .registers 4
    .catch Ljava/net/ConnectException; {:try_start .. :try_end} :catch_ce
    :try_start
    new-instance v0, Ljava/net/Socket;
    const-string v1, "127.0.0.1"
    invoke-direct {v0, v1, p0}, Ljava/net/Socket;-><init>(Ljava/lang/String;I)V
    :try_end
    const-string v0, "unexpected-connect"
    return-object v0
    :catch_ce
    const-string v0, "caught-offline"
    return-object v0
.end method

.method public static runOkHttpHook(I)Ljava/lang/String;
    .registers 5
    new-instance v0, Lokhttp3/OkHttpClient;
    invoke-direct {v0}, Lokhttp3/OkHttpClient;-><init>()V
    new-instance v1, Lokhttp3/Request$Builder;
    invoke-direct {v1}, Lokhttp3/Request$Builder;-><init>()V

    new-instance v2, Ljava/lang/StringBuilder;
    invoke-direct {v2}, Ljava/lang/StringBuilder;-><init>()V
    const-string v3, "http://127.0.0.1:"
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2, p0}, Ljava/lang/StringBuilder;->append(I)Ljava/lang/StringBuilder;
    const-string v3, "/users/alice?v=7"
    invoke-virtual {v2, v3}, Ljava/lang/StringBuilder;->append(Ljava/lang/String;)Ljava/lang/StringBuilder;
    invoke-virtual {v2}, Ljava/lang/StringBuilder;->toString()Ljava/lang/String;
    move-result-object v2

    invoke-virtual {v1, v2}, Lokhttp3/Request$Builder;->url(Ljava/lang/String;)Lokhttp3/Request$Builder;
    move-result-object v1
    const-string v2, "X-Trace"
    const-string v3, "req-99"
    invoke-virtual {v1, v2, v3}, Lokhttp3/Request$Builder;->header(Ljava/lang/String;Ljava/lang/String;)Lokhttp3/Request$Builder;
    move-result-object v1
    const-string v2, "Authorization"
    const-string v3, "Bearer real-token"
    invoke-virtual {v1, v2, v3}, Lokhttp3/Request$Builder;->header(Ljava/lang/String;Ljava/lang/String;)Lokhttp3/Request$Builder;
    move-result-object v1
    invoke-virtual {v1}, Lokhttp3/Request$Builder;->build()Lokhttp3/Request;
    move-result-object v1

    invoke-virtual {v0, v1}, Lokhttp3/OkHttpClient;->newCall(Lokhttp3/Request;)Lokhttp3/Call;
    move-result-object v0
    invoke-interface {v0}, Lokhttp3/Call;->execute()Lokhttp3/Response;
    move-result-object v0
    invoke-virtual {v0}, Lokhttp3/Response;->body()Lokhttp3/ResponseBody;
    move-result-object v0
    invoke-virtual {v0}, Lokhttp3/ResponseBody;->string()Ljava/lang/String;
    move-result-object v0
    return-object v0
.end method
""",
}


class _MiniProvider:
    def __init__(self, sources):
        self._sources = dict(sources)
        self._ann_cache = {}
        self.patches = {}

    def has_class(self, desc):
        return desc in self._sources

    def get_source(self, desc):
        return self._sources.get(desc)

    def get_super(self, desc):
        src = self._sources.get(desc)
        if not src:
            return None
        for ln in src.splitlines():
            st = ln.strip()
            if st.startswith(".super "):
                return st.split()[-1]
        return None

    def get_interfaces(self, desc):
        src = self._sources.get(desc)
        if not src:
            return []
        return [ln.strip().split()[-1] for ln in src.splitlines() if ln.strip().startswith(".implements ")]

    def get_class(self, desc):
        src = self._sources.get(desc)
        if not src:
            return []
        _cls, mds = parse_class(src)
        return mds

    def get_class_annotations(self, desc):
        if desc not in self._ann_cache:
            src = self._sources.get(desc)
            self._ann_cache[desc] = parse_class_annotations(src) if src else {
                "annotations": [], "generic_signature": None, "annotation_defaults": {}
            }
        return self._ann_cache[desc]


def _build_vm(*, net_mode="live", responder=None, allowed_pkgs=()):
    prov = _MiniProvider(SMALI_CLASSES)
    vm = DalvikVM()
    vm.class_provider = prov
    stubs = AndroidStubs(vm=vm)
    vm.runtime = type("_RT", (), {
        "stubs": stubs,
        "resolve_invoke": lambda _s, cls, n, sig, a, virt: stubs.resolve(cls, n, sig, a, virt),
    })()
    for desc in SMALI_CLASSES:
        for md in prov.get_class(desc):
            vm.registry[(md.cls, md.name, md.sig)] = md
            vm._registered_classes.add(md.cls)
    seam_cfg = SeamConfig.from_profile("faithful")
    seam_cfg.allowed_hook_packages = set(allowed_pkgs)
    seam_cfg.net_mode = net_mode
    seam_cfg.apply_to_vm(vm)
    vm.hook_gate_enabled = True
    vm.allowed_hook_packages = set(allowed_pkgs)
    vm.lenient = False
    bt = BoundaryTraceRecorder()
    stubs._boundary_trace = bt
    net_log = NetLog()
    install_net_stubs(stubs, responder=responder, net_log=net_log, net_mode=net_mode)
    return vm, stubs, net_log, bt


def test_step6_3_retrofit_reflection_and_live_loopback_socket():
    captured_requests = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def do_GET(self):
            captured_requests.append({
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
            })
            payload = b'{"user":"alice","v":7}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # 1. Offline gate rejects Socket.connect with catchable java.net.ConnectException
        vm_off, stubs_off, _log_off, _bt_off = _build_vm(net_mode="offline")
        res_off = vm_off.invoke("Lcom/test/Caller;", "runOfflineSocket", "(I)Ljava/lang/String;", [port])
        assert getattr(res_off, "text", res_off) == "caught-offline"

        # 2. Live loopback HTTP via Smali Retrofit InvocationHandler + annotation/generics reflection + real Socket
        vm_live, stubs_live, net_log, _bt_live = _build_vm(net_mode="live", allowed_pkgs=())
        res = vm_live.invoke("Lcom/test/Caller;", "runLive", "(I)Ljava/lang/String;", [port])
        assert getattr(res, "text", res) == 'com.test.UserDto|{"user":"alice","v":7}'
        assert len(captured_requests) == 1
        assert captured_requests[0]["path"] == "/users/alice?v=7"
        assert captured_requests[0]["headers"].get("x-trace") == "req-99"
        assert captured_requests[0]["headers"].get("authorization") == "Bearer real-token"
        # Zero okhttp3/retrofit2/app hook hits in faithful mode
        assert not any(p.startswith(("Lokhttp3/", "Lretrofit2/", "Lcom/test/")) for p in vm_live.hook_hits_by_pkg)
        # Socket request recorded on NetLog
        assert any(
            e["req"].method == "GET" and f"127.0.0.1:{port}/users/alice?v=7" in e["req"].url
            for e in net_log.entries
        )

        # Verify AnnotationDefault & Class.getAnnotation directly via reflection stubs
        q_cls = vm_live.intern_class("Lretrofit2/http/Query;")
        enc_m = stubs_live._cls_getmethod([q_cls, "encoded", []])
        assert stubs_live._method_getdefaultvalue([enc_m]) == 0
        dto_cls = vm_live.intern_class("Lcom/test/UserDto;")
        dto_anns = stubs_live._cls_getannotations([dto_cls])
        assert len(dto_anns.data) == 1 and dto_anns.data[0].cls == "Lretrofit2/http/GET;"
    finally:
        srv.shutdown()
        srv.server_close()


def test_step6_3_boundary_equivalence_okhttp_hook_vs_socket():
    payload = b'{"user":"alice","v":7}'

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # Run A: OkHttp3 stub (replayresponder returning identical JSON + host header)
        rr = ReplayResponder()
        rr.add(f"GET http://127.0.0.1:{port}/users/alice?v=7", NetResponse(200, {}, payload, "OK"))
        vm_hook, _s_a, _log_a, bt_hook = _build_vm(
            net_mode="replay",
            responder=rr,
            allowed_pkgs=("Lokhttp3/", "Lretrofit2/"),
        )
        # Normalize default Host header match between OkHttp stub and raw HTTP/1.1 wire header
        out_hook = vm_hook.invoke("Lcom/test/Caller;", "runOkHttpHook", "(I)Ljava/lang/String;", [port])
        assert getattr(out_hook, "text", out_hook) == payload.decode("utf-8")

        # Run B: Hook OFF (faithful), executing real DEX proxy + Socket over loopback
        vm_real, _s_b, _log_b, bt_real = _build_vm(net_mode="live", allowed_pkgs=())
        out_real = vm_real.invoke("Lcom/test/Caller;", "runLive", "(I)Ljava/lang/String;", [port])
        assert getattr(out_real, "text", out_real) == 'com.test.UserDto|' + payload.decode("utf-8")

        # Strip HTTP/1.1 transport framing headers (host, connection) so semantic NET traces match identically
        for ev in bt_real.events:
            if ev.get("boundary") == "net":
                ev["header_keys"] = [k for k in (ev.get("header_keys") or ()) if k not in ("host", "connection")]
        for ev in bt_hook.events:
            if ev.get("boundary") == "net":
                ev["header_keys"] = [k for k in (ev.get("header_keys") or ()) if k not in ("host", "connection")]

        eq, info = compare_boundary_traces(bt_hook, bt_real, boundary="net", ignore_net_origin=True)
        assert eq is True, f"Boundary diff: {info}"
        assert vm_real.hook_hits_by_pkg == {}
    finally:
        srv.shutdown()
        srv.server_close()
