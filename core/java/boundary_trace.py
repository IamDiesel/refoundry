# -*- coding: utf-8 -*-
"""core.java.boundary_trace — Aufzeichnung & Normalisierung an der Umgebungsgrenze (Plan_Revision3 §2.6).

Erfasst drei kanonische Grenzen:
  1) SQL (`sqlite3`)   -> (op, normalized_sql, bind_types)
  2) NET (`Socket`/`HttpURLConnection`) -> (origin, method, url_norm, sorted_header_keys, body_len)
     (niemals Request-Bodies!)
  3) VIEW (`ViewTree`) -> (op, view_cls, res_id_hex, text_digest_len, child_count)

Dient als verbindlicher A/B-Beleg beim Abbau einer Paketausnahme im Profil `faithful`.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TS_QUERY_RE = re.compile(r"^(?:ts|timestamp|_t|nonce|req_id|request_id|t|_|sig|signature|date)$", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_VFS_PATH_RE = re.compile(r"/data/(?:data|user/\d+)/[^/\s\"']+/databases/([^/\s\"']+)")


def normalize_sql(sql: str) -> str:
    s = _WS_RE.sub(" ", str(sql or "").strip())
    s = _VFS_PATH_RE.sub(lambda m: f"<DB_DIR>/{m.group(1)}", s)
    return s


def normalize_url(url: str) -> str:
    try:
        sp = urlsplit(str(url or ""))
        if not sp.query:
            return urlunsplit((sp.scheme.lower(), sp.netloc.lower(), sp.path, "", ""))
        kept = [
            (k, ("<TS>" if _TS_QUERY_RE.match(k) else v))
            for k, v in parse_qsl(sp.query, keep_blank_values=True)
        ]
        kept.sort(key=lambda it: (it[0], it[1]))
        return urlunsplit((sp.scheme.lower(), sp.netloc.lower(), sp.path, urlencode(kept), ""))
    except Exception:
        return str(url or "")


class BoundaryTraceRecorder:
    """Thread-lokal/deterministisch normalisierter Ereignisspeicher für SQL/NET/VIEW."""

    def __init__(self) -> None:
        self.events: List[Dict[str, Any]] = []

    def record_sql(self, op: str, sql: str, bind_types: Optional[List[str]] = None) -> None:
        self.events.append({
            "boundary": "sql",
            "op": str(op or "exec"),
            "sql": normalize_sql(sql),
            "bind_types": list(bind_types or ()),
        })

    def record_net(self, origin: str, method: str, url: str, headers: Optional[Dict[str, Any]] = None, body_len: int = 0) -> None:
        hdr_keys = sorted(str(k).lower() for k in (headers or {}).keys())
        self.events.append({
            "boundary": "net",
            "origin": str(origin or ""),
            "method": str(method or "GET").upper(),
            "url": normalize_url(url),
            "header_keys": hdr_keys,
            "body_len": int(body_len or 0),
        })

    def record_view(self, op: str, view_cls: str, res_id: Any = None, text: Any = None, child_count: int = 0) -> None:
        txt_s = str(text or "")
        digest = hashlib.sha256(txt_s.encode("utf-8", "replace")).hexdigest()[:12] if txt_s else ""
        rid = str(res_id) if res_id not in (None, "", 0) else ""
        self.events.append({
            "boundary": "view",
            "op": str(op or "node"),
            "view_cls": str(view_cls or ""),
            "res_id": rid,
            "text_len": len(txt_s),
            "text_sha12": digest,
            "child_count": int(child_count or 0),
        })

    def snapshot_view_tree(self, tree) -> None:
        if tree is None or getattr(tree, "root", None) is None:
            return
        for nd in tree.nodes():
            self.record_view(
                "tree_node",
                getattr(nd, "cls", ""),
                res_id=getattr(nd, "vid", None),
                text=getattr(nd, "text", None),
                child_count=len(getattr(nd, "children", ()) or ()),
            )

    def normalized(self, boundary: Optional[str] = None) -> List[Dict[str, Any]]:
        if boundary is None:
            return list(self.events)
        return [e for e in self.events if e.get("boundary") == boundary]


def compare_boundary_traces(
    with_hook: BoundaryTraceRecorder | List[Dict[str, Any]],
    without_hook: BoundaryTraceRecorder | List[Dict[str, Any]],
    *,
    boundary: Optional[str] = None,
    ignore_net_origin: bool = False,
) -> Tuple[bool, Dict[str, Any]]:
    """Vergleicht zwei Boundary-Traces. Gleichheit belegt identische Wirkung an der Umgebungsgrenze."""
    a = with_hook.normalized(boundary) if isinstance(with_hook, BoundaryTraceRecorder) else [
        e for e in with_hook if boundary is None or e.get("boundary") == boundary
    ]
    b = without_hook.normalized(boundary) if isinstance(without_hook, BoundaryTraceRecorder) else [
        e for e in without_hook if boundary is None or e.get("boundary") == boundary
    ]

    def _norm_entry(ent: Dict[str, Any]) -> Dict[str, Any]:
        d = dict(ent)
        if ignore_net_origin and d.get("boundary") == "net":
            d.pop("origin", None)
        return d

    na = [_norm_entry(x) for x in a]
    nb = [_norm_entry(x) for x in b]
    if na == nb:
        return True, {"equal": True, "len_a": len(na), "len_b": len(nb), "first_diff_idx": None}

    first_idx = None
    for i in range(min(len(na), len(nb))):
        if na[i] != nb[i]:
            first_idx = i
            break
    if first_idx is None:
        first_idx = min(len(na), len(nb))
    return False, {
        "equal": False,
        "len_a": len(na),
        "len_b": len(nb),
        "first_diff_idx": first_idx,
        "a_at": na[first_idx] if first_idx < len(na) else None,
        "b_at": nb[first_idx] if first_idx < len(nb) else None,
    }
