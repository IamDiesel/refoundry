# -*- coding: utf-8 -*-
"""core.hw.system_events_provider — Modulare System-Events: Permissions, Deeplinks, Broadcasts, FCM Push & Billing.

Ermöglicht sowohl Nutzer (GUI) als auch KI (MCP) konsistente Eingriffe ohne ADB:
  - Laufzeit-Permissions (`checkSelfPermission`, `requestPermissions` -> `onRequestPermissionsResult`)
  - Deeplink- (`ACTION_VIEW` -> `onNewIntent`) & Broadcast-Injektor (`trigger_broadcast`)
  - Firebase Cloud Messaging (`FirebaseMessaging.getToken`, `RemoteMessage` -> `FirebaseMessagingService.onMessageReceived`)
  - Google Play Billing Szenarien (`pro_override`, Produkte, `trigger_purchase_update` -> `PurchasesUpdatedListener.onPurchasesUpdated`)
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from core.java.objects import JArray, JObject, JString

COMMON_PERMISSIONS = (
    "android.permission.CAMERA",
    "android.permission.ACCESS_FINE_LOCATION",
    "android.permission.ACCESS_COARSE_LOCATION",
    "android.permission.BLUETOOTH_SCAN",
    "android.permission.BLUETOOTH_CONNECT",
    "android.permission.RECORD_AUDIO",
    "android.permission.POST_NOTIFICATIONS",
    "android.permission.READ_EXTERNAL_STORAGE",
    "android.permission.WRITE_EXTERNAL_STORAGE",
)


def _txt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, JString):
        return v.text or ""
    if isinstance(v, JObject) and "text" in v.fields:
        return str(v.fields["text"] or "")
    return str(v)


class SystemEventsProvider:
    """Zentrales Subsystem für Permissions, Deeplinks/Broadcasts, FCM Push & Play Billing."""

    def __init__(self, bus: Any) -> None:
        self.bus = bus
        self._lock = threading.RLock()
        self.default_grant: bool = True
        self.permissions: Dict[str, bool] = {p: True for p in COMMON_PERMISSIONS}
        self.fcm_token: str = "sim-fcm-token-0001"
        self.fcm_topics: List[str] = []
        self.billing_defaults: Dict[str, Any] = {
            "pro_override": False,
            "entitled_products": ["pro_monthly"],
            "response_code": 0,
        }
        self.history: List[Dict[str, Any]] = []

    def set_permission(self, perm: str, granted: bool) -> Dict[str, bool]:
        p = str(perm or "").strip()
        if not p:
            return dict(self.permissions)
        with self._lock:
            self.permissions[p] = bool(granted)
        self.bus.emit("system_events", "info", "permission", p, "GRANTED" if granted else "DENIED")
        return dict(self.permissions)

    def set_all_permissions(self, granted: bool) -> Dict[str, bool]:
        with self._lock:
            self.default_grant = bool(granted)
            for p in list(self.permissions.keys()):
                self.permissions[p] = bool(granted)
        self.bus.emit("system_events", "info", "permission_all", "*", "GRANTED" if granted else "DENIED")
        return dict(self.permissions)

    def is_granted(self, perm: str) -> bool:
        p = str(perm or "").strip()
        with self._lock:
            if p in self.permissions:
                return bool(self.permissions[p])
            return bool(self.default_grant)

    def check_permission_int(self, perm: str) -> int:
        return 0 if self.is_granted(perm) else -1

    def _active_stubs(self) -> Any:
        return self.bus.active_stubs()

    def inject_deeplink(
        self,
        uri: str,
        action: str = "android.intent.action.VIEW",
        extras: Optional[Dict[str, Any]] = None,
    ) -> int:
        u = str(uri or "").strip()
        intent = JObject("Landroid/content/Intent;", {
            "action": str(action or "android.intent.action.VIEW"),
            "$uri": u,
            "uri": u,
            "extras": dict(extras or {}),
        })
        st = self._active_stubs()
        delivered = 0
        if st is not None:
            st._last_deeplink_intent = intent
            vm = getattr(st, "vm", None)
            act = (
                getattr(st, "_current_activity", None)
                or getattr(st, "_current_activity_obj", None)
                or getattr(st, "current_activity", None)
            )
            if isinstance(act, JObject):
                try:
                    act.fields["$intent"] = intent
                except Exception:
                    pass
                if vm is not None and hasattr(vm, "invoke_virtual"):
                    try:
                        vm.invoke_virtual(act, "onNewIntent", "(Landroid/content/Intent;)V", (act, intent))
                        delivered += 1
                    except Exception:
                        pass
            if hasattr(st, "trigger_broadcast"):
                try:
                    delivered += int(st.trigger_broadcast(intent) or 0)
                except Exception:
                    pass
        self.history.append({"kind": "deeplink", "uri": u, "action": action, "delivered": delivered, "ts": int(time.time())})
        self.bus.emit("system_events", "in", "deeplink", u, f"delivered={delivered}")
        return delivered

    def inject_broadcast(self, action: str, extras: Optional[Dict[str, Any]] = None) -> int:
        act_str = str(action or "").strip()
        intent = JObject("Landroid/content/Intent;", {
            "action": act_str,
            "extras": dict(extras or {}),
        })
        st = self._active_stubs()
        delivered = 0
        if st is not None and hasattr(st, "trigger_broadcast"):
            try:
                delivered = int(st.trigger_broadcast(intent) or 0)
            except Exception:
                delivered = 0
        self.history.append({"kind": "broadcast", "action": act_str, "delivered": delivered, "ts": int(time.time())})
        self.bus.emit("system_events", "in", "broadcast", act_str, f"delivered={delivered}")
        return delivered

    def inject_fcm_message(
        self,
        title: str = "Test-Push",
        body: str = "Nachricht",
        data: Optional[Dict[str, str]] = None,
        topic: str = "",
    ) -> int:
        dmap = JObject("Ljava/util/HashMap;", {str(k): JString(str(v)) for k, v in (data or {}).items()})
        notif = JObject("Lcom/google/firebase/messaging/RemoteMessage$Notification;", {
            "_title": str(title or ""),
            "_body": str(body or ""),
        })
        rm = JObject("Lcom/google/firebase/messaging/RemoteMessage;", {
            "_data": dmap,
            "_notif": notif,
            "_from": topic or "/topics/all",
            "_msg_id": f"sim-msg-{int(time.time() * 1000)}",
        })
        st = self._active_stubs()
        delivered = 0
        if st is not None:
            st._last_fcm_message = rm
            vm = getattr(st, "vm", None)
            svcs = list(getattr(st, "_fcm_services", ()) or ())
            for svc in svcs:
                if isinstance(svc, JObject) and vm is not None and hasattr(vm, "invoke_virtual"):
                    try:
                        vm.invoke_virtual(svc, "onMessageReceived", "(Lcom/google/firebase/messaging/RemoteMessage;)V", (svc, rm))
                        delivered += 1
                    except Exception:
                        pass
        self.history.append({"kind": "fcm", "title": title, "body": body, "delivered": delivered, "ts": int(time.time())})
        self.bus.emit("system_events", "in", "fcm_push", title or "FCM", f"delivered={delivered}")
        return delivered

    def set_billing_scenario(
        self,
        pro_override: Optional[bool] = None,
        products: Optional[List[str]] = None,
        response_code: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if pro_override is not None:
                self.billing_defaults["pro_override"] = bool(pro_override)
            if products is not None:
                self.billing_defaults["entitled_products"] = [str(p).strip() for p in products if str(p).strip()]
            if response_code is not None:
                self.billing_defaults["response_code"] = int(response_code)
            snap = dict(self.billing_defaults)
        st = self._active_stubs()
        if st is not None:
            from core.java.crypto_billing_g11 import _get_billing_state
            bst = _get_billing_state(st)
            bst.update(snap)
        self.bus.emit("system_events", "info", "billing_scenario", "pro=" + str(snap["pro_override"]), str(snap["entitled_products"]))
        return snap

    def trigger_purchase_update(self, product_id: str = "pro_monthly", state: int = 1, acknowledged: bool = True) -> int:
        from core.java.crypto_billing_g11 import _get_billing_state, _make_purchase_obj

        pid = str(product_id or "pro_monthly").strip()
        with self._lock:
            prods = list(self.billing_defaults.get("entitled_products") or [])
            if pid and pid not in prods:
                prods.append(pid)
            self.billing_defaults["entitled_products"] = prods
            self.billing_defaults["pro_override"] = True
            code = int(self.billing_defaults.get("response_code", 0))

        st = self._active_stubs()
        delivered = 0
        if st is not None:
            bst = _get_billing_state(st)
            bst["pro_override"] = True
            bst["entitled_products"] = list(prods)
            po = _make_purchase_obj(pid)
            po.fields["_state"] = int(state)
            po.fields["_ack"] = 1 if acknowledged else 0
            br = JObject("Lcom/android/billingclient/api/BillingResult;", {"_code": code, "_msg": "OK"})
            plist = JObject("Ljava/util/ArrayList;", {"__items": [po]})
            vm = getattr(st, "vm", None)
            for cli in list(getattr(st, "_billing_clients", ()) or ()):
                lst = cli.fields.get("_listener") if isinstance(cli, JObject) else None
                if isinstance(lst, JObject) and vm is not None and hasattr(vm, "invoke_virtual"):
                    try:
                        vm.invoke_virtual(
                            lst,
                            "onPurchasesUpdated",
                            "(Lcom/android/billingclient/api/BillingResult;Ljava/util/List;)V",
                            (lst, br, plist),
                        )
                        delivered += 1
                    except Exception:
                        pass
        self.history.append({"kind": "billing_purchase", "product": pid, "delivered": delivered, "ts": int(time.time())})
        self.bus.emit("system_events", "in", "billing_purchase", pid, f"delivered={delivered}")
        return delivered


def install_system_events_stubs(stubs: Any, bus: Any = None) -> Optional[SystemEventsProvider]:
    """Verdrahtet Permissions, RequestPermissions, FirebaseMessaging & RemoteMessage auf `SystemEventsProvider`."""
    if stubs is None:
        return None
    from core.hw.bus import attach_hw_bus

    b = attach_hw_bus(stubs, bus)
    if getattr(b, "system_events", None) is None:
        b.register_provider("system_events", SystemEventsProvider(b))
    prov0: SystemEventsProvider = b.system_events

    def _prov() -> SystemEventsProvider:
        hb = getattr(stubs, "_hw_bus", None)
        p = getattr(hb, "system_events", None)
        return p if p is not None else prov0

    # 1) Permissions dynamisch
    for pcls in (
        "Landroid/content/Context;",
        "Landroid/content/ContextWrapper;",
        "Landroid/app/Activity;",
        "Landroidx/appcompat/app/AppCompatActivity;",
        "Landroidx/fragment/app/FragmentActivity;",
    ):
        stubs.register(pcls, "checkSelfPermission", "(Ljava/lang/String;)I",
                       lambda a: _prov().check_permission_int(_txt(a[1]) if len(a) > 1 else ""))
    stubs.register("Landroidx/core/content/ContextCompat;", "checkSelfPermission", "(Landroid/content/Context;Ljava/lang/String;)I",
                   lambda a: _prov().check_permission_int(_txt(a[1]) if len(a) > 1 else ""))
    stubs.register("Landroid/content/pm/PackageManager;", "checkPermission", "(Ljava/lang/String;Ljava/lang/String;)I",
                   lambda a: _prov().check_permission_int(_txt(a[1]) if len(a) > 1 else ""))

    def _req_perms(a):
        if len(a) < 3 or not isinstance(a[0], JObject):
            return None
        act = a[0]
        perms_arr = a[1]
        req_code = int(a[2]) if isinstance(a[2], int) else 0
        plist = list(perms_arr.data) if isinstance(perms_arr, JArray) else []
        grants = [_prov().check_permission_int(_txt(p)) for p in plist]
        res_arr = JArray("[I", grants)
        vm = getattr(stubs, "vm", None)
        if vm is not None and hasattr(vm, "invoke_virtual"):
            try:
                vm.invoke_virtual(act, "onRequestPermissionsResult", "(I[Ljava/lang/String;[I)V", (act, req_code, perms_arr, res_arr))
            except Exception:
                pass
        return None

    for rcls in ("Landroid/app/Activity;", "Landroidx/appcompat/app/AppCompatActivity;", "Landroidx/fragment/app/FragmentActivity;"):
        stubs.register(rcls, "requestPermissions", "([Ljava/lang/String;I)V", _req_perms)
    stubs.register("Landroidx/core/app/ActivityCompat;", "requestPermissions", "(Landroid/app/Activity;[Ljava/lang/String;I)V",
                   lambda a: _req_perms([a[0], a[1], a[2]]) if len(a) > 2 else None)

    # 2) Firebase Cloud Messaging
    FM = "Lcom/google/firebase/messaging/FirebaseMessaging;"
    RM = "Lcom/google/firebase/messaging/RemoteMessage;"
    RMN = "Lcom/google/firebase/messaging/RemoteMessage$Notification;"
    FMS = "Lcom/google/firebase/messaging/FirebaseMessagingService;"
    stubs.__dict__.setdefault("_fcm_services", [])

    stubs.register(FM, "getInstance", f"(){FM}", lambda a: JObject(FM, {}))
    stubs.register(FM, "getToken", "()Lcom/google/android/gms/tasks/Task;",
                   lambda a: JObject("Lcom/google/android/gms/tasks/Task;", {"$done": True, "$res": JString(_prov().fcm_token)}))
    stubs.register(FM, "subscribeToTopic", "(Ljava/lang/String;)Lcom/google/android/gms/tasks/Task;",
                   lambda a: (_prov().fcm_topics.append(_txt(a[1])) if len(a) > 1 and _txt(a[1]) not in _prov().fcm_topics else None, JObject("Lcom/google/android/gms/tasks/Task;", {"$done": True, "$res": None}))[1])
    stubs.register(FMS, "<init>", "()V",
                   lambda a: (stubs._fcm_services.append(a[0]) if a and isinstance(a[0], JObject) and a[0] not in stubs._fcm_services else None, a[0] if a else None)[1])
    stubs.register(RM, "getData", "()Ljava/util/Map;", lambda a: a[0].fields.get("_data") if a and isinstance(a[0], JObject) else JObject("Ljava/util/HashMap;", {}))
    stubs.register(RM, "getNotification", f"(){RMN}", lambda a: a[0].fields.get("_notif") if a and isinstance(a[0], JObject) else None)
    stubs.register(RM, "getFrom", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_from", "")) if a and isinstance(a[0], JObject) else JString(""))
    stubs.register(RM, "getMessageId", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_msg_id", "")) if a and isinstance(a[0], JObject) else JString(""))
    stubs.register(RMN, "getTitle", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_title", "")) if a and isinstance(a[0], JObject) else JString(""))
    stubs.register(RMN, "getBody", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_body", "")) if a and isinstance(a[0], JObject) else JString(""))
    return _prov()
