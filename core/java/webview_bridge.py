# -*- coding: utf-8 -*-
"""core.java.webview_bridge — G4: Interaktives Inline-WebView DOM, CookieManager & @JavascriptInterface."""
from __future__ import annotations

from html.parser import HTMLParser
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urljoin, urlparse

from core.java.objects import JObject, JString

_JS_CALL_RE = re.compile(r"^\s*(?:return\s+)?([A-Za-z_]\w*)\.([A-Za-z_]\w*)\((.*)\)\s*;?\s*$", re.DOTALL)
_DOM_GET_VAL_RE = re.compile(
    r"""^\s*(?:return\s+)?document\.(?:getElementById|querySelector)\(\s*['"]([#.\[\]=A-Za-z0-9_-]+)['"]\s*\)\.value\s*;?\s*$"""
)
_DOM_SET_VAL_RE = re.compile(
    r"""^\s*document\.(?:getElementById|querySelector)\(\s*['"]([#.\[\]=A-Za-z0-9_-]+)['"]\s*\)\.value\s*=\s*(['"])(.*?)\2\s*;?\s*$""",
    re.DOTALL,
)


def _s(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, JString):
        return v.text or ""
    if isinstance(v, JObject) and "text" in v.fields:
        return str(v.fields["text"] or "")
    return str(v)


def _domain_key(url: str) -> str:
    u = str(url or "").strip()
    if "://" in u:
        return (urlparse(u).netloc or "").split(":", 1)[0].lower() or "default"
    return u.split("/", 1)[0].split(":", 1)[0].lower() or "default"


def _cookie_store(stubs: Any) -> Dict[str, Dict[str, str]]:
    return stubs.__dict__.setdefault("_webview_cookies", {})


def set_cookie(stubs: Any, url: str, value: str) -> None:
    dom = _domain_key(url)
    raw = str(value or "").split(";", 1)[0].strip()
    if "=" in raw:
        k, v = raw.split("=", 1)
        _cookie_store(stubs).setdefault(dom, {})[k.strip()] = v.strip()


def get_cookie_header(stubs: Any, url: str) -> str:
    dom = _domain_key(url)
    store = _cookie_store(stubs)
    merged: Dict[str, str] = {}
    for sdom, kv in store.items():
        if dom == sdom or dom.endswith("." + sdom) or sdom.endswith("." + dom):
            merged.update(kv)
    return "; ".join(f"{k}={v}" for k, v in merged.items())


def install_webview_grundset(stubs: Any, tree: Any = None) -> None:
    """Registriert CookieManager- und WebViewDatabase-Stubs fuer G4."""
    if stubs is None or getattr(stubs, "_g4_installed", False):
        return
    stubs._g4_installed = True
    CM = "Landroid/webkit/CookieManager;"
    cm_inst = JObject(CM, {})
    stubs.register(CM, "getInstance", "()Landroid/webkit/CookieManager;", lambda a: cm_inst)
    stubs.register(CM, "setCookie", "(Ljava/lang/String;Ljava/lang/String;)V",
                   lambda a: set_cookie(stubs, _s(a[1]), _s(a[2])) if len(a) > 2 else None)
    stubs.register(CM, "setCookie", "(Ljava/lang/String;Ljava/lang/String;Landroid/webkit/ValueCallback;)V",
                   lambda a: set_cookie(stubs, _s(a[1]), _s(a[2])) if len(a) > 2 else None)
    stubs.register(CM, "getCookie", "(Ljava/lang/String;)Ljava/lang/String;",
                   lambda a: (lambda c: JString(c) if c else None)(get_cookie_header(stubs, _s(a[1]) if len(a) > 1 else "")))
    stubs.register(CM, "setAcceptCookie", "(Z)V", lambda a: None)
    stubs.register(CM, "setAcceptThirdPartyCookies", "(Landroid/webkit/WebView;Z)V", lambda a: None)
    stubs.register(CM, "removeAllCookies", "(Landroid/webkit/ValueCallback;)V",
                   lambda a: (_cookie_store(stubs).clear(), None)[1])
    stubs.register(CM, "removeAllCookie", "()V",
                   lambda a: (_cookie_store(stubs).clear(), None)[1])
    stubs.register(CM, "removeExpiredCookie", "()V", lambda a: None)
    stubs.register(CM, "hasCookies", "()Z",
                   lambda a: 1 if any(_cookie_store(stubs).values()) else 0)
    stubs.register(CM, "flush", "()V", lambda a: None)

    WV = "Landroid/webkit/WebView;"
    stubs.register(WV, "setDownloadListener", "(Landroid/webkit/DownloadListener;)V",
                   lambda a: a[0].fields.__setitem__("$download_listener", a[1]) if len(a) > 1 and isinstance(a[0], JObject) else None)
    def _wv_remove_js_iface(a):
        if len(a) > 1 and isinstance(a[0], JObject):
            nm = _s(a[1])
            a[0].fields.get("$js_interfaces", {}).pop(nm, None)
            stubs.__dict__.get("_wv_js_interfaces", {}).pop(nm, None)
        return None
    stubs.register(WV, "removeJavascriptInterface", "(Ljava/lang/String;)V", _wv_remove_js_iface)
    stubs.register(WV, "getWebViewClassLoader", "()Ljava/lang/ClassLoader;",
                   lambda a: JObject("Ljava/lang/ClassLoader;", {}))

    WS = "Landroid/webkit/WebSettings;"
    stubs.register(WS, "setJavaScriptEnabled", "(Z)V",
                   lambda a: a[0].fields.__setitem__("$js", bool(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)
    stubs.register(WS, "getJavaScriptEnabled", "()Z",
                   lambda a: 1 if (a and isinstance(a[0], JObject) and a[0].fields.get("$js", True)) else 0)
    stubs.register(WS, "setDomStorageEnabled", "(Z)V",
                   lambda a: a[0].fields.__setitem__("$dom", bool(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)
    stubs.register(WS, "getDomStorageEnabled", "()Z",
                   lambda a: 1 if (a and isinstance(a[0], JObject) and a[0].fields.get("$dom", True)) else 0)
    stubs.register(WS, "setUserAgentString", "(Ljava/lang/String;)V",
                   lambda a: a[0].fields.__setitem__("$ua", _s(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)
    stubs.register(WS, "getUserAgentString", "()Ljava/lang/String;",
                   lambda a: JString(a[0].fields.get("$ua", "Mozilla/5.0 (Linux; Android 14) Chrome/124.0 Mobile") if a and isinstance(a[0], JObject) else "Mozilla/5.0"))
    stubs.register(WS, "setSupportZoom", "(Z)V", lambda a: None)
    stubs.register(WS, "setLoadWithOverviewMode", "(Z)V", lambda a: None)
    stubs.register(WS, "setUseWideViewPort", "(Z)V", lambda a: None)
    stubs.register(WS, "getDefaultUserAgent", "(Landroid/content/Context;)Ljava/lang/String;",
                   lambda a: JString("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"))

    CSM = "Landroid/webkit/CookieSyncManager;"
    csm_inst = JObject(CSM, {})
    stubs.register(CSM, "createInstance", f"(Landroid/content/Context;){CSM}", lambda a: csm_inst)
    stubs.register(CSM, "getInstance", f"(){CSM}", lambda a: csm_inst)
    for _csm_m in ("sync", "startSync", "stopSync", "resetSync"):
        stubs.register(CSM, _csm_m, "()V", lambda a: None)


class _InteractiveDomParser(HTMLParser):
    """Extrahiert Formulare, Inputs, Selects, Images, Scripts, Buttons und Links fuer das Inline-WebView-DOM."""

    def __init__(self, base_url: str = ""):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.forms: List[Dict[str, Any]] = []
        self.elements: List[Dict[str, Any]] = []
        self.scripts: List[str] = []
        self._cur_form: Optional[Dict[str, Any]] = None
        self._cur_btn: Optional[Dict[str, Any]] = None
        self._cur_link: Optional[Dict[str, Any]] = None
        self._cur_ta: Optional[Dict[str, Any]] = None
        self._cur_sel: Optional[Dict[str, Any]] = None
        self._cur_opt: Optional[Dict[str, Any]] = None
        self._cur_text_el: Optional[Dict[str, Any]] = None
        self._in_script: bool = False
        self._script_buf: List[str] = []
        self._hidden_stack: List[bool] = []

    @staticmethod
    def _is_el_hidden(amap: Dict[str, str]) -> bool:
        if "hidden" in amap:
            return True
        st = (amap.get("style") or "").lower().replace(" ", "")
        return ("display:none" in st) or ("visibility:hidden" in st)

    def _is_hidden(self) -> bool:
        return any(self._hidden_stack)

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        amap = {str(k).lower(): (v if v is not None else "") for k, v in attrs}
        if t == "script":
            self._in_script = True
            self._script_buf = []
            return
        if t not in ("input", "img", "br", "hr", "meta", "link"):
            self._hidden_stack.append(self._is_el_hidden(amap))
        if self._is_hidden() or self._is_el_hidden(amap):
            return
        if t == "form":
            self._cur_form = {
                "action": urljoin(self.base_url, amap.get("action", "") or "") if self.base_url else amap.get("action", ""),
                "method": (amap.get("method") or "GET").upper(),
                "fields": [],
            }
            self.forms.append(self._cur_form)
        elif t == "input":
            itype = (amap.get("type") or "text").lower()
            name = amap.get("name") or amap.get("id") or ""
            vid = amap.get("id") or name or f"inp_{len(self.elements)}"
            if itype in ("submit", "button"):
                el = {
                    "kind": "button",
                    "id": vid,
                    "label": amap.get("value") or "Submit",
                    "onclick": amap.get("onclick") or "",
                    "form": self._cur_form,
                }
                self.elements.append(el)
            elif itype != "hidden":
                el = {
                    "kind": "input",
                    "id": vid,
                    "name": name or vid,
                    "type": itype,
                    "value": amap.get("value") or "",
                    "placeholder": amap.get("placeholder") or name or vid,
                }
                self.elements.append(el)
                if self._cur_form is not None and name:
                    self._cur_form["fields"].append(name)
            elif self._cur_form is not None and name:
                self._cur_form.setdefault("hidden", {})[name] = amap.get("value") or ""
        elif t == "select":
            vid = amap.get("id") or amap.get("name") or f"sel_{len(self.elements)}"
            name = amap.get("name") or vid
            self._cur_sel = {
                "kind": "select",
                "id": vid,
                "name": name,
                "options": [],
                "value": "",
            }
            if self._cur_form is not None and name:
                self._cur_form["fields"].append(name)
        elif t == "option" and self._cur_sel is not None:
            self._cur_opt = {
                "value": amap.get("value"),
                "label": "",
                "selected": "selected" in amap,
            }
        elif t == "img":
            alt = amap.get("alt") or amap.get("title") or "image"
            src = amap.get("src") or ""
            vid = amap.get("id") or f"img_{len(self.elements)}"
            self.elements.append({"kind": "img", "id": vid, "alt": alt, "src": src})
        elif t == "textarea":
            vid = amap.get("id") or amap.get("name") or f"ta_{len(self.elements)}"
            self._cur_ta = {
                "kind": "input",
                "id": vid,
                "name": amap.get("name") or vid,
                "type": "text",
                "value": "",
                "placeholder": amap.get("placeholder") or vid,
            }
        elif t == "button":
            self._cur_btn = {
                "kind": "button",
                "id": amap.get("id") or amap.get("name") or f"btn_{len(self.elements)}",
                "label": "",
                "onclick": amap.get("onclick") or "",
                "type": (amap.get("type") or "submit").lower(),
                "form": self._cur_form,
            }
        elif t == "a":
            href = amap.get("href") or ""
            full_href = urljoin(self.base_url, href) if (self.base_url and href and not href.startswith("javascript:")) else href
            self._cur_link = {
                "kind": "link",
                "id": amap.get("id") or "",
                "href": full_href,
                "onclick": amap.get("onclick") or "",
                "label": "",
            }
        elif t in ("p", "div", "span", "h1", "h2", "h3", "h4", "label") and amap.get("id"):
            self._cur_text_el = {"kind": "text_id", "id": amap["id"], "text": ""}

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._script_buf.append(data)
            return
        if self._is_hidden():
            return
        if self._cur_btn is not None:
            self._cur_btn["label"] += data
        if self._cur_link is not None:
            self._cur_link["label"] += data
        if self._cur_ta is not None:
            self._cur_ta["value"] += data
        if self._cur_opt is not None:
            self._cur_opt["label"] += data
        if self._cur_text_el is not None:
            self._cur_text_el["text"] += data

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script":
            self._in_script = False
            sc = "".join(self._script_buf).strip()
            if sc and len(self.scripts) < 16:
                self.scripts.append(sc)
            self._script_buf = []
            return
        if t not in ("input", "img", "br", "hr", "meta", "link") and self._hidden_stack:
            was_hidden = self._is_hidden()
            self._hidden_stack.pop()
            if was_hidden:
                self._cur_btn = None
                self._cur_link = None
                self._cur_ta = None
                self._cur_sel = None
                self._cur_opt = None
                self._cur_text_el = None
                return
        if t == "option" and self._cur_opt is not None and self._cur_sel is not None:
            lbl = self._cur_opt["label"].strip()
            val = lbl if self._cur_opt["value"] is None else str(self._cur_opt["value"])
            self._cur_sel["options"].append({"value": val, "label": lbl or val})
            if self._cur_opt["selected"] or not self._cur_sel["value"]:
                self._cur_sel["value"] = val
            self._cur_opt = None
        elif t == "select" and self._cur_sel is not None:
            self.elements.append(self._cur_sel)
            self._cur_sel = None
        elif t == "button" and self._cur_btn is not None:
            self._cur_btn["label"] = self._cur_btn["label"].strip() or "Button"
            self.elements.append(self._cur_btn)
            self._cur_btn = None
        elif t == "a" and self._cur_link is not None:
            self._cur_link["label"] = self._cur_link["label"].strip() or self._cur_link["href"]
            if self._cur_link["label"]:
                self.elements.append(self._cur_link)
            self._cur_link = None
        elif t == "textarea" and self._cur_ta is not None:
            self._cur_ta["value"] = self._cur_ta["value"].strip()
            self.elements.append(self._cur_ta)
            self._cur_ta = None
        elif t in ("p", "div", "span", "h1", "h2", "h3", "h4", "label") and self._cur_text_el is not None:
            self._cur_text_el["text"] = self._cur_text_el["text"].strip()
            self.elements.append(self._cur_text_el)
            self._cur_text_el = None
        elif t == "form":
            self._cur_form = None


def _split_js_args(raw: str) -> List[Any]:
    txt = (raw or "").strip()
    if not txt:
        return []
    parts: List[str] = []
    cur: List[str] = []
    q: Optional[str] = None
    esc = False
    depth = 0
    for ch in txt:
        if esc:
            cur.append(ch)
            esc = False
            continue
        if ch == "\\" and q is not None:
            cur.append(ch)
            esc = True
            continue
        if ch in ("'", '"'):
            if q is None:
                q = ch
            elif q == ch:
                q = None
            cur.append(ch)
            continue
        if q is None:
            if ch in ("(", "[", "{"):
                depth += 1
            elif ch in (")", "]", "}"):
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
                continue
        cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())

    out: List[Any] = []
    for p in parts:
        if len(p) >= 2 and ((p[0] == "'" and p[-1] == "'") or (p[0] == '"' and p[-1] == '"')):
            out.append(p[1:-1])
        elif p == "true":
            out.append(True)
        elif p == "false":
            out.append(False)
        elif p in ("null", "undefined"):
            out.append(None)
        else:
            try:
                out.append(float(p) if "." in p else int(p))
            except Exception:
                out.append(p)
    return out


def _count_sig_params(sig: str) -> int:
    inner = sig[sig.index("(") + 1:sig.index(")")] if "(" in sig else ""
    p_cnt = 0
    i = 0
    while i < len(inner):
        c = inner[i]
        if c == "L":
            i = inner.index(";", i) + 1
            p_cnt += 1
        elif c == "[":
            i += 1
        else:
            i += 1
            p_cnt += 1
    return p_cnt


def _find_bridge_method(vm: Any, cls_desc: str, mname: str, argc: int) -> Optional[str]:
    if vm is None:
        return None
    cp = getattr(vm, "class_provider", None)
    reg = getattr(vm, "registry", None) or {}
    cur = cls_desc
    seen = set()
    while cur and cur not in seen:
        seen.add(cur)
        cf = getattr(cp, "get", lambda _c: None)(cur) if cp is not None else None
        if cf is not None:
            for (nm, sig), _ in (getattr(cf, "methods", {}) or {}).items():
                if nm == mname and _count_sig_params(sig) == argc:
                    return sig
        for (rc, rnm, rsig) in reg.keys():
            if rc == cur and rnm == mname and _count_sig_params(rsig) == argc:
                return rsig
        cur = vm.super_of(cur) if hasattr(vm, "super_of") else None
    return None


def _to_dalvik_arg(val: Any, ptype: str) -> Any:
    if val is None:
        return None
    if ptype == "Ljava/lang/String;":
        return JString(str(val))
    if ptype == "Z":
        return 1 if val else 0
    if ptype in ("I", "J", "S", "B"):
        try:
            return int(val)
        except Exception:
            return 0
    if ptype in ("F", "D"):
        try:
            return float(val)
        except Exception:
            return 0.0
    if isinstance(val, str):
        return JString(val)
    return val


def _py_from_dalvik(v: Any) -> Any:
    if isinstance(v, JString):
        return v.text
    if isinstance(v, JObject) and v.cls == "Ljava/lang/String;":
        return str(v.fields.get("value", ""))
    return v


def _sig_types_list(sig: str) -> List[str]:
    inner = sig[sig.index("(") + 1:sig.index(")")] if "(" in sig else ""
    out: List[str] = []
    i = 0
    while i < len(inner):
        st = i
        while i < len(inner) and inner[i] == "[":
            i += 1
        if i < len(inner) and inner[i] == "L":
            i = inner.index(";", i) + 1
        elif i < len(inner):
            i += 1
        out.append(inner[st:i])
    return out


def _safe_eval_expr(expr: str) -> Any:
    """Wertet einfache sichere JS-Literale / Arithmetik / String-Konkatenation ohne Nebenwirkungen aus."""
    import ast
    s = str(expr or "").strip()
    if s.startswith("return "):
        s = s[7:].strip()
    s = s.rstrip(";").strip()
    if not s or len(s) > 256:
        return None
    if s in ("true", "false", "null", "undefined"):
        return {"true": True, "false": False}.get(s)
    # JSON / literal
    try:
        return json.loads(s)
    except Exception:
        pass
    try:
        node = ast.parse(s, mode="eval")
        def _eval_node(nd):
            if isinstance(nd, ast.Expression):
                return _eval_node(nd.body)
            if isinstance(nd, ast.Constant) and isinstance(nd.value, (int, float, str, bool)):
                return nd.value
            if isinstance(nd, ast.UnaryOp) and isinstance(nd.op, (ast.UAdd, ast.USub)):
                v = _eval_node(nd.operand)
                return +v if isinstance(nd.op, ast.UAdd) else -v
            if isinstance(nd, ast.BinOp):
                lv, rv = _eval_node(nd.left), _eval_node(nd.right)
                if isinstance(nd.op, ast.Add):
                    if isinstance(lv, str) or isinstance(rv, str):
                        return f"{lv}{rv}"
                    return lv + rv
                if isinstance(nd.op, ast.Sub):
                    return lv - rv
                if isinstance(nd.op, ast.Mult):
                    return lv * rv
                if isinstance(nd.op, ast.Div) and rv != 0:
                    return lv / rv
            raise ValueError("unsupported")
        return _eval_node(node)
    except Exception:
        return None


class PlaywrightWebViewBackend:
    """Optionaler Headless-Chromium-Adapter via Playwright (mit sauberem Native-Fallback)."""

    @staticmethod
    def is_available() -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except Exception:
            return False

    @classmethod
    def render_html(cls, html: str, url: str = "about:blank", js: str = "") -> Optional[Dict[str, Any]]:
        """Rendert optional ueber headless Chromium falls Playwright verfuegbar ist; sonst None."""
        if not cls.is_available():
            return None
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                try:
                    page = browser.new_page()
                    page.set_content(html or "", wait_until="domcontentloaded")
                    js_res = page.evaluate(js) if js else None
                    return {"html": page.content(), "title": page.title(), "js_result": js_res, "backend": "playwright"}
                finally:
                    browser.close()
        except Exception:
            return None


def _notify_url_override(stubs: Any, vm: Any, recv: Any, url: str) -> bool:
    """Erfasst OAuth-/Custom-Scheme-Redirects und ruft WebViewClient.shouldOverrideUrlLoading."""
    u = str(url or "")
    if not u:
        return False
    is_oauth = any(k in u.lower() for k in ("code=", "access_token=", "callback", "oauth")) or not u.startswith(("http://", "https://", "file://", "data:", "about:", "javascript:"))
    if is_oauth and stubs is not None:
        stubs.__dict__.setdefault("_oauth_redirects", []).append(u)
    wvc = recv.fields.get("$wv_client") if isinstance(recv, JObject) else None
    if isinstance(wvc, JObject) and vm is not None and hasattr(vm, "invoke_virtual"):
        for sig in ("(Landroid/webkit/WebView;Ljava/lang/String;)Z", "(Landroid/webkit/WebView;Landroid/webkit/WebResourceRequest;)Z"):
            try:
                arg = JString(u) if "Ljava/lang/String;" in sig else JObject("Landroid/webkit/WebResourceRequest;", {"_url": u})
                rv = vm.invoke_virtual(wvc, "shouldOverrideUrlLoading", sig, (wvc, recv, arg))
                if rv:
                    return True
            except Exception:
                continue
    return False


def eval_webview_js(
    stubs: Any,
    vm: Any,
    tree: Any,
    wv_node: Any,
    recv: Any,
    js_code: str,
    value_cb: Any = None,
) -> Any:
    """Statement-faehiger JS-Mini-Interpreter (var/let/const, if/else, JSON.*, DOM-Mutation & @JavascriptInterface)."""
    code = str(js_code or "").strip()
    if code.startswith("javascript:"):
        code = code[len("javascript:"):].strip()
    # IIFE-Wrapper `(function(){ ... })()` entpacken
    m_iife = re.match(r"^\(?\s*function\s*\(\s*\)\s*\{(.*)\}\s*\)?\s*\(\s*\)\s*;?\s*$", code, re.DOTALL)
    if m_iife:
        code = m_iife.group(1).strip()

    dom_inputs = wv_node.props.setdefault("wv_dom_inputs", {}) if wv_node is not None else {}
    js_env = wv_node.props.setdefault("$js_env", {}) if wv_node is not None else {}
    lstore = stubs.__dict__.setdefault("_web_local_storage", {}) if stubs is not None else {}
    cur_url = (wv_node.props.get("web_url") if wv_node is not None else "") or ""

    def _find_dom_nodes(sel_raw: str) -> List[Any]:
        key = sel_raw.strip().strip("'\"").lstrip("#.")
        if wv_node is None or not key:
            return []
        hits = []
        for ch in wv_node.walk():
            if ch is wv_node:
                continue
            if (
                ch.vid in (key, f"wv_inp_{key}", f"wv_el_{key}", f"wv_btn_{key}", f"wv_sel_{key}")
                or ch.props.get("$dom_id") == key
                or ch.props.get("$dom_name") == key
            ):
                hits.append(ch)
        return hits

    def _split_stmts(src: str) -> List[str]:
        out: List[str] = []
        cur: List[str] = []
        q: Optional[str] = None
        esc = False
        b_depth = 0
        p_depth = 0
        for ch in src:
            if esc:
                cur.append(ch)
                esc = False
                continue
            if ch == "\\" and q is not None:
                cur.append(ch)
                esc = True
                continue
            if ch in ("'", '"', "`"):
                if q is None:
                    q = ch
                elif q == ch:
                    q = None
                cur.append(ch)
                continue
            if q is None:
                if ch == "{":
                    b_depth += 1
                elif ch == "}":
                    b_depth = max(0, b_depth - 1)
                    cur.append(ch)
                    if b_depth == 0 and p_depth == 0:
                        s_t = "".join(cur).strip()
                        if s_t:
                            out.append(s_t)
                        cur = []
                    continue
                elif ch == "(":
                    p_depth += 1
                elif ch == ")":
                    p_depth = max(0, p_depth - 1)
                elif ch in (";", "\n") and b_depth == 0 and p_depth == 0:
                    s_t = "".join(cur).strip()
                    if s_t:
                        out.append(s_t)
                    cur = []
                    continue
            cur.append(ch)
        tail = "".join(cur).strip()
        if tail:
            out.append(tail)
        return out

    def _eval_expr(expr: str) -> Any:
        s = str(expr or "").strip()
        if s.startswith("return "):
            s = s[7:].strip()
        s = s.rstrip(";").strip()
        if not s:
            return None
        if s in js_env:
            return js_env[s]
        if s in ("true", "false", "null", "undefined"):
            return {"true": True, "false": False}.get(s)
        if len(s) >= 2 and (
            (s[0] == '"' and s[-1] == '"' and '"' not in s[1:-1].replace('\\"', ""))
            or (s[0] == "'" and s[-1] == "'" and "'" not in s[1:-1].replace("\\'", ""))
        ):
            return _safe_eval_expr(s)
        m_js_str = re.match(r"""^JSON\.stringify\(\s*(.+)\s*\)$""", s, re.DOTALL)
        if m_js_str:
            return json.dumps(_eval_expr(m_js_str.group(1)))
        m_js_prs = re.match(r"""^JSON\.parse\(\s*(.+)\s*\)$""", s, re.DOTALL)
        if m_js_prs:
            raw_v = _eval_expr(m_js_prs.group(1))
            try:
                return json.loads(str(raw_v))
            except Exception:
                return None
        m_ls_get = re.match(r"""^localStorage\.getItem\(\s*(['"])(.*?)\1\s*\)$""", s)
        if m_ls_get:
            return lstore.get(m_ls_get.group(2))
        if s == "document.cookie":
            return get_cookie_header(stubs, cur_url or "https://localhost/") if stubs is not None else ""
        if s == "document.title":
            t_nd = wv_node.find("wv_title") if wv_node is not None else None
            return t_nd.text if t_nd is not None else ""
        if s in ("window.location.href", "location.href", "document.URL"):
            return cur_url
        m_dom_r = re.match(
            r"""^document\.(?:getElementById|querySelector)\(\s*(['"])(.*?)\1\s*\)\.(value|innerHTML|textContent|style\.display)$""",
            s,
        )
        if m_dom_r:
            sel, prop = m_dom_r.group(2), m_dom_r.group(3)
            key = sel.lstrip("#.")
            if prop == "value" and key in dom_inputs:
                return dom_inputs[key]
            nds = _find_dom_nodes(sel)
            if nds:
                nd0 = nds[0]
                if prop == "style.display":
                    return "none" if not nd0.visible else "block"
                return nd0.text
            return ""
        if (m_get := _DOM_GET_VAL_RE.match(s)):
            key = m_get.group(1).lstrip("#.")
            return dom_inputs.get(key, "")
        m_call = re.match(r"""^(?:window\.)?([A-Za-z_][\w$]*)\.([A-Za-z_][\w$]*)\((.*)\)$""", s, re.DOTALL)
        if m_call:
            if_name, m_name, raw_args = m_call.groups()
            ifaces = {}
            if isinstance(recv, JObject):
                ifaces.update(recv.fields.get("$js_interfaces") or {})
            if not ifaces and wv_node is not None:
                ifaces.update(wv_node.props.get("$js_interfaces") or {})
            ifaces.update(getattr(stubs, "_wv_js_interfaces", {}) or {})
            bridge_obj = ifaces.get(if_name)
            if isinstance(bridge_obj, JObject) and vm is not None:
                raw_parts = _split_js_args(raw_args)
                py_args = [js_env[a] if (isinstance(a, str) and a in js_env) else a for a in raw_parts]
                msig = _find_bridge_method(vm, bridge_obj.cls, m_name, len(py_args))
                if msig:
                    ptypes = _sig_types_list(msig)
                    dargs = [_to_dalvik_arg(a, t) for a, t in zip(py_args, ptypes)]
                    try:
                        raw_ret = vm.invoke_virtual(bridge_obj, m_name, msig, tuple([bridge_obj] + dargs))
                        return _py_from_dalvik(raw_ret)
                    except Exception:
                        return None
        # Einfache Variablen-Substitution fuer Ausdruecke
        if re.search(r"[+\-*/=<>!]", s):
            sub_s = s
            for vk, vv in sorted(js_env.items(), key=lambda kv: -len(kv[0])):
                sub_s = re.sub(rf"\b{re.escape(vk)}\b", json.dumps(vv), sub_s)
            for cmp_m in (
                (r"^(.+?)\s*===\s*(.+)$", lambda a, b: a == b),
                (r"^(.+?)\s*!==\s*(.+)$", lambda a, b: a != b),
                (r"^(.+?)\s*==\s*(.+)$", lambda a, b: a == b),
                (r"^(.+?)\s*!=\s*(.+)$", lambda a, b: a != b),
                (r"^(.+?)\s*>=\s*(.+)$", lambda a, b: a >= b),
                (r"^(.+?)\s*<=\s*(.+)$", lambda a, b: a <= b),
                (r"^(.+?)\s*>\s*(.+)$", lambda a, b: a > b),
                (r"^(.+?)\s*<\s*(.+)$", lambda a, b: a < b),
            ):
                m_c = re.match(cmp_m[0], sub_s)
                if m_c:
                    try:
                        return bool(cmp_m[1](_eval_expr(m_c.group(1)), _eval_expr(m_c.group(2))))
                    except Exception:
                        return False
            ev = _safe_eval_expr(sub_s)
            if ev is not None:
                return ev
        return _safe_eval_expr(s)

    def _exec_block(stmts_list: List[str], depth: int = 0) -> Tuple[Any, bool]:
        if depth > 6:
            return None, False
        last = None
        i = 0
        while i < len(stmts_list):
            s = stmts_list[i].strip()
            i += 1
            if not s or s.startswith("//"):
                continue
            # if (...) { ... } [else { ... }]
            m_if = re.match(r"^if\s*\((.+?)\)\s*\{(.*)\}\s*(?:else\s*\{(.*)\})?$", s, re.DOTALL)
            if m_if:
                cond_val = bool(_eval_expr(m_if.group(1)))
                then_b = m_if.group(2)
                else_b = m_if.group(3)
                if not else_b and i < len(stmts_list) and stmts_list[i].strip().startswith("else"):
                    m_el = re.match(r"^else\s*\{(.*)\}$", stmts_list[i].strip(), re.DOTALL)
                    if m_el:
                        else_b = m_el.group(1)
                        i += 1
                branch = then_b if cond_val else (else_b or "")
                last, did_ret = _exec_block(_split_stmts(branch), depth + 1)
                if did_ret:
                    return last, True
                continue
            if s.startswith("return "):
                return _eval_expr(s[7:]), True
            if s == "return":
                return None, True
            m_decl = re.match(r"^(?:var|let|const)\s+([A-Za-z_][\w$]*)\s*=\s*(.+)$", s, re.DOTALL)
            if m_decl:
                val = _eval_expr(m_decl.group(2))
                js_env[m_decl.group(1)] = val
                last = val
                continue
            m_dom_w = re.match(
                r"""^document\.(?:getElementById|querySelector)\(\s*(['"])(.*?)\1\s*\)\.(value|innerHTML|textContent|style\.display)\s*=\s*(.+)$""",
                s,
                re.DOTALL,
            )
            if m_dom_w:
                sel, prop, rhs = m_dom_w.group(2), m_dom_w.group(3), _eval_expr(m_dom_w.group(4))
                rhs_s = "" if rhs is None else str(rhs)
                key = sel.lstrip("#.")
                if prop == "value":
                    dom_inputs[key] = rhs_s
                for nd in _find_dom_nodes(sel):
                    if prop in ("innerHTML", "textContent", "value"):
                        nd.text = re.sub(r"<[^>]+>", "", rhs_s) if prop == "innerHTML" else rhs_s
                    elif prop == "style.display":
                        nd.visible = (rhs_s.strip().lower() != "none")
                if tree is not None:
                    tree.touch()
                last = rhs_s
                continue
            m_ls_set = re.match(r"""^localStorage\.setItem\(\s*(['"])(.*?)\1\s*,\s*(.+)\)$""", s, re.DOTALL)
            if m_ls_set:
                val = _eval_expr(m_ls_set.group(3))
                lstore[m_ls_set.group(2)] = "" if val is None else str(val)
                last = lstore[m_ls_set.group(2)]
                continue
            m_ls_rm = re.match(r"""^localStorage\.removeItem\(\s*(['"])(.*?)\1\s*\)$""", s)
            if m_ls_rm:
                lstore.pop(m_ls_rm.group(2), None)
                last = None
                continue
            m_ck_set = re.match(r"""^document\.cookie\s*=\s*(.+)$""", s, re.DOTALL)
            if m_ck_set:
                cv = str(_eval_expr(m_ck_set.group(1)) or "")
                if stubs is not None:
                    set_cookie(stubs, cur_url or "https://localhost/", cv)
                last = cv
                continue
            m_loc_set = re.match(r"""^(?:window\.)?location(?:\.href)?\s*=\s*(.+)$""", s, re.DOTALL)
            if m_loc_set:
                tgt_u = str(_eval_expr(m_loc_set.group(1)) or "")
                if wv_node is not None:
                    wv_node.props["web_url"] = tgt_u
                if not _notify_url_override(stubs, vm, recv, tgt_u):
                    rec_fn = getattr(stubs, "_record_web_event", None)
                    if callable(rec_fn):
                        rec_fn("webview_js_nav", tgt_u, node=wv_node)
                last = tgt_u
                continue
            if (m_set := _DOM_SET_VAL_RE.match(s)):
                key = m_set.group(1).lstrip("#.")
                val = m_set.group(3)
                dom_inputs[key] = val
                for nd in _find_dom_nodes(key):
                    if nd.cls == "EditText":
                        nd.text = val
                if tree is not None:
                    tree.touch()
                last = val
                continue
            m_assign = re.match(r"^([A-Za-z_][\w$]*)\s*=\s*(.+)$", s, re.DOTALL)
            if m_assign and m_assign.group(1) in js_env:
                val = _eval_expr(m_assign.group(2))
                js_env[m_assign.group(1)] = val
                last = val
                continue
            last = _eval_expr(s)
        return last, False

    res, _ = _exec_block(_split_stmts(code))

    if isinstance(value_cb, JObject):
        j_s = json.dumps(res) if res is not None else "null"
        if vm is not None and hasattr(vm, "invoke_virtual"):
            try:
                vm.invoke_virtual(value_cb, "onReceiveValue", "(Ljava/lang/Object;)V", (value_cb, JString(j_s)))
                return res
            except Exception:
                pass
        if stubs is not None and hasattr(stubs, "resolve"):
            try:
                stubs.resolve(value_cb.cls, "onReceiveValue", "(Ljava/lang/Object;)V", [value_cb, JString(j_s)], True)
            except Exception:
                pass
    return res


def render_html_into_webview(
    stubs: Any,
    vm: Any,
    tree: Any,
    wv_node: Any,
    recv: Any,
    url: str,
    html_text: str,
    ViewNode: Any,
) -> None:
    """Rendert HTML als interaktive ViewNodes (Titel, Texte, Inputs, Buttons, Links) in `wv_node`."""
    if wv_node is None or not html_text:
        return
    try:
        from services.webview_inspector_service import _DomInspectorParser
        prs = _DomInspectorParser(base_url=url)
        prs.feed(html_text)
        prs.close()
    except Exception:
        prs = None

    dprs = _InteractiveDomParser(base_url=url)
    try:
        dprs.feed(html_text)
        dprs.close()
    except Exception:
        pass

    wv_node.children.clear()
    dom_inputs = wv_node.props.setdefault("wv_dom_inputs", {})
    if prs is not None and prs.title:
        wv_node.add(ViewNode("TextView", vid="wv_title", text=prs.title))
    if prs is not None:
        for bi, (_tg, btxt) in enumerate(prs.text_blocks[:64]):
            wv_node.add(ViewNode("TextView", vid=f"wv_txt_{bi}", text=btxt[:240]))

    def _navigate_url(next_u: str, method: str = "GET", form_body: bytes = b"") -> None:
        if not next_u:
            return
        if next_u.startswith("javascript:"):
            eval_webview_js(stubs, vm, tree, wv_node, recv, next_u[11:])
            return
        kind = "webview_postUrl" if method == "POST" else "webview_loadUrl"
        rec_fn = getattr(stubs, "_record_web_event", None)
        if callable(rec_fn):
            rec_fn(kind, next_u, node=wv_node)
        else:
            load_into_webview(stubs, vm, tree, wv_node, recv, next_u, ViewNode, method=method, body=form_body)

    for el in dprs.elements[:64]:
        ek = el.get("kind")
        if ek == "input":
            nm = str(el.get("name") or el.get("id") or "field")
            init_v = str(el.get("value") or "")
            if init_v:
                dom_inputs[nm] = init_v
            ed = ViewNode(
                "EditText",
                vid=f"wv_inp_{nm}",
                text=dom_inputs.get(nm, init_v),
                clickable=True,
                focusable=True,
                props={
                    "hint": el.get("placeholder") or nm,
                    "$dom_id": el.get("id") or nm,
                    "$dom_name": nm,
                    "h": 36,
                    "$on_change_fn": lambda val, _k=nm, _d=dom_inputs: _d.__setitem__(_k, str(val)),
                },
            )
            wv_node.add(ed)
        elif ek == "select":
            nm = str(el.get("name") or el.get("id") or "select")
            opts = list(el.get("options") or ())
            cur_v = str(el.get("value") or (opts[0]["value"] if opts else ""))
            dom_inputs[nm] = cur_v
            sel_nd = ViewNode(
                "Spinner",
                vid=f"wv_sel_{el.get('id') or nm}",
                text=next((o["label"] for o in opts if o["value"] == cur_v), cur_v),
                clickable=True,
                props={"$dom_id": el.get("id") or nm, "$dom_name": nm, "$options": opts, "h": 36},
            )
            def _cycle_opt(_v=None, _nd=sel_nd, _opts=opts, _nm=nm):
                if not _opts:
                    return
                vals = [o["value"] for o in _opts]
                idx = (vals.index(dom_inputs.get(_nm, "")) + 1) % len(vals) if dom_inputs.get(_nm, "") in vals else 0
                dom_inputs[_nm] = _opts[idx]["value"]
                _nd.text = _opts[idx]["label"]
                if tree is not None:
                    tree.touch()
            sel_nd.on_click = _cycle_opt
            wv_node.add(sel_nd)
        elif ek == "img":
            wv_node.add(
                ViewNode(
                    "ImageView",
                    vid=f"wv_img_{el.get('id') or len(wv_node.children)}",
                    props={"$dom_id": el.get("id") or "", "desc": el.get("alt") or "image", "src": el.get("src") or "", "h": 64},
                )
            )
        elif ek == "text_id":
            wv_node.add(
                ViewNode(
                    "TextView",
                    vid=f"wv_el_{el.get('id')}",
                    text=str(el.get("text") or "")[:240],
                    props={"$dom_id": el.get("id"), "h": 28},
                )
            )
        elif ek == "button":
            lbl = str(el.get("label") or "Submit")
            onclick = str(el.get("onclick") or "")
            form = el.get("form")
            def _on_btn(_v=None, _oc=onclick, _fm=form):
                if _oc:
                    eval_webview_js(stubs, vm, tree, wv_node, recv, _oc)
                    return
                if _fm is not None:
                    payload = dict(_fm.get("hidden") or {})
                    for fnm in (_fm.get("fields") or ()):
                        payload[fnm] = dom_inputs.get(fnm, "")
                    action = _fm.get("action") or url
                    meth = (_fm.get("method") or "GET").upper()
                    if meth == "POST":
                        _navigate_url(action, method="POST", form_body=urlencode(payload).encode("utf-8"))
                    else:
                        sep = "&" if "?" in action else "?"
                        _navigate_url(f"{action}{sep}{urlencode(payload)}" if payload else action, method="GET")
            btn_nd = ViewNode("Button", vid=f"wv_btn_{el.get('id')}", text=lbl, clickable=True, props={"$dom_id": el.get("id") or "", "h": 36})
            btn_nd.on_click = _on_btn
            wv_node.add(btn_nd)
        elif ek == "link":
            href = str(el.get("href") or "")
            lbl = str(el.get("label") or href)
            oc = str(el.get("onclick") or "")
            def _on_link(_v=None, _h=href, _oc=oc):
                if _oc:
                    eval_webview_js(stubs, vm, tree, wv_node, recv, _oc)
                elif _h:
                    _navigate_url(_h, method="GET")
            lnk_nd = ViewNode(
                "TextView",
                vid=f"wv_lnk_{len(wv_node.children)}",
                text=lbl[:120],
                clickable=bool(href or oc),
                props={"$dom_id": el.get("id") or "", "color": "#2563eb", "h": 28},
            )
            if href or oc:
                lnk_nd.on_click = _on_link
            wv_node.add(lnk_nd)
    for sc_body in dprs.scripts[:16]:
        eval_webview_js(stubs, vm, tree, wv_node, recv, sc_body)
    if tree is not None:
        tree.touch()


def load_into_webview(
    stubs: Any,
    vm: Any,
    tree: Any,
    wv_node: Any,
    recv: Any,
    url: str,
    ViewNode: Any,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: bytes = b"",
    app_root: Optional[str] = None,
) -> Optional[str]:
    """Laedt `http(s)` ueber `stubs.net_fire` (falls aktiv) oder Assets und rendert HTML in `wv_node`."""
    u = str(url or "")
    if u.startswith("javascript:"):
        eval_webview_js(stubs, vm, tree, wv_node, recv, u[11:])
        return None
    html_out = ""
    if u.startswith(("http://", "https://")) and callable(getattr(stubs, "net_fire", None)):
        hdrs = dict(headers or {})
        ck = get_cookie_header(stubs, u)
        if ck and "Cookie" not in hdrs and "cookie" not in hdrs:
            hdrs["Cookie"] = ck
        try:
            resp = stubs.net_fire(method, u, hdrs, body or b"")
            rhdrs = getattr(resp, "headers", None) or {}
            loc_redir = None
            for hk, hv in rhdrs.items():
                hk_l = str(hk).lower()
                if hk_l == "set-cookie" and hv:
                    set_cookie(stubs, u, str(hv))
                elif hk_l == "location" and hv:
                    loc_redir = str(hv)
            if loc_redir and _notify_url_override(stubs, vm, recv, loc_redir):
                return ""
            rbody = getattr(resp, "body", b"") or b""
            if isinstance(rbody, (bytes, bytearray)) and rbody.strip():
                txt = bytes(rbody).decode("utf-8", errors="replace")
                if "<" in txt and ">" in txt:
                    html_out = txt
        except Exception:
            html_out = ""
    elif u.startswith("file:///android_asset/") and app_root:
        rel = u[len("file:///android_asset/"):].lstrip("/")
        cand = os.path.join(app_root, "assets", rel.replace("/", os.sep))
        if os.path.isfile(cand):
            try:
                with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                    html_out = fh.read()
            except Exception:
                html_out = ""
    if html_out and wv_node is not None:
        render_html_into_webview(stubs, vm, tree, wv_node, recv, u, html_out, ViewNode)
    return html_out


def handle_webview_vhook(
    stubs: Any,
    vm: Any,
    tree: Any,
    recv: Any,
    cls: str,
    name: str,
    sig: str,
    logical: tuple,
    text_fn: Any,
    record_web_event: Any,
    ViewNode: Any,
    app_root: Optional[str] = None,
) -> Tuple[bool, Any]:
    """Behandelt WebView-Methoden im DalvikVM `_vhook` inkl. JS-Bridge, Cookies & live Net."""
    if not (cls == "Landroid/webkit/WebView;" or recv.cls == "Landroid/webkit/WebView;"
            or getattr(recv.fields.get("$view"), "cls", "") == "WebView"):
        return False, None
    wv_node = recv.fields.get("$view")
    hist = recv.fields.setdefault("$wv_history", [])
    if name == "loadUrl" and len(logical) > 1:
        u = text_fn(logical[1])
        if u and not u.startswith("javascript:"):
            if not hist or hist[-1] != u:
                hist.append(u)
        record_web_event("webview_loadUrl", u, node=wv_node)
        hdrs: Dict[str, str] = {}
        if len(logical) > 2 and isinstance(logical[2], JObject):
            raw_m = logical[2].fields.get("map") or {}
            for k, v in raw_m.items():
                hdrs[str(k)] = text_fn(v)
        load_into_webview(stubs, vm, tree, wv_node, recv, u, ViewNode, method="GET", headers=hdrs, app_root=app_root)
        return True, None
    if name in ("loadData", "loadDataWithBaseURL") and len(logical) > 1:
        u = text_fn(logical[1]) if name == "loadDataWithBaseURL" else "data:text/html"
        html_s = text_fn(logical[2] if name == "loadDataWithBaseURL" and len(logical) > 2 else logical[1])
        if u and (not hist or hist[-1] != u):
            hist.append(u)
        record_web_event("webview_loadData", u or "data:text/html", extra={"html": html_s}, node=wv_node)
        if html_s and wv_node is not None:
            render_html_into_webview(stubs, vm, tree, wv_node, recv, u or "data:text/html", html_s, ViewNode)
        return True, None
    if name == "postUrl" and len(logical) > 1:
        u = text_fn(logical[1])
        post_b = bytes(int(x) & 0xFF for x in (getattr(logical[2], "data", None) or ())) if len(logical) > 2 else b""
        if u and (not hist or hist[-1] != u):
            hist.append(u)
        record_web_event("webview_postUrl", u, node=wv_node)
        load_into_webview(stubs, vm, tree, wv_node, recv, u, ViewNode, method="POST", body=post_b, app_root=app_root)
        return True, None
    if name == "canGoBack":
        return True, 1 if len(hist) > 1 else 0
    if name == "goBack":
        if len(hist) > 1:
            hist.pop()
            prev_u = hist[-1]
            record_web_event("webview_goBack", prev_u, node=wv_node)
            load_into_webview(stubs, vm, tree, wv_node, recv, prev_u, ViewNode, method="GET", app_root=app_root)
        return True, None
    if name == "reload":
        if hist:
            cur_u = hist[-1]
            record_web_event("webview_reload", cur_u, node=wv_node)
            load_into_webview(stubs, vm, tree, wv_node, recv, cur_u, ViewNode, method="GET", app_root=app_root)
        return True, None
    if name == "evaluateJavascript" and len(logical) > 1:
        js_s = text_fn(logical[1])
        cb = logical[2] if len(logical) > 2 else None
        record_web_event("webview_evalJs", "", extra={"js": js_s})
        eval_webview_js(stubs, vm, tree, wv_node, recv, js_s, value_cb=cb)
        return True, None
    if name == "addJavascriptInterface" and len(logical) > 2:
        iface_obj = logical[1]
        iface_nm = text_fn(logical[2])
        if iface_nm and isinstance(iface_obj, JObject):
            recv.fields.setdefault("$js_interfaces", {})[iface_nm] = iface_obj
            if wv_node is not None:
                wv_node.props.setdefault("$js_interfaces", {})[iface_nm] = iface_obj
            stubs.__dict__.setdefault("_wv_js_interfaces", {})[iface_nm] = iface_obj
        return True, None
    if name == "getSettings":
        ws_obj = recv.fields.get("$wv_settings")
        if not isinstance(ws_obj, JObject):
            ws_obj = JObject("Landroid/webkit/WebSettings;", {"$ua": "Mozilla/5.0 (Linux; Android 14) Chrome/124.0 Mobile", "$js": True, "$dom": True})
            recv.fields["$wv_settings"] = ws_obj
        return True, ws_obj
    if name in ("setWebViewClient", "setWebChromeClient") and len(logical) > 1:
        recv.fields["$wv_client" if "View" in name else "$wc_client"] = logical[1]
        return True, None
    if name == "setDownloadListener" and len(logical) > 1:
        recv.fields["$download_listener"] = logical[1]
        return True, None
    if name == "removeJavascriptInterface" and len(logical) > 1:
        iface_nm = text_fn(logical[1])
        recv.fields.get("$js_interfaces", {}).pop(iface_nm, None)
        if wv_node is not None:
            wv_node.props.get("$js_interfaces", {}).pop(iface_nm, None)
        stubs.__dict__.get("_wv_js_interfaces", {}).pop(iface_nm, None)
        return True, None
    if name == "getUrl":
        u = (wv_node.props.get("web_url") if wv_node is not None else "") or ""
        return True, JString(u) if u else None
    if name == "getTitle":
        t_nd = wv_node.find("wv_title") if wv_node is not None else None
        return True, JString(t_nd.text) if (t_nd is not None and t_nd.text) else None
    return False, None
