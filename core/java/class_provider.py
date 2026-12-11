# -*- coding: utf-8 -*-
"""core.java.class_provider — Lazy-Klassenquelle fuer die DalvikVM (X1-Erweiterung, „Bereich debuggen").

Die VM zieht fehlende App-Klassen bei `invoke` ueber einen ClassProvider nach. Dadurch ist
„eine Funktion samt aller aufgerufenen Funktionen debuggen" identisch zu „ganze App debuggen":
derselbe Mechanismus, nur ein anderer Einstieg. Zielagnostisch.

Zwei Quellen:
  - TextClassProvider: aus eingefuegtem Smali-Text (ein .class- oder mehrere .method-Bloecke).
  - StudioClassProvider: aus dem Smali-Baum des Studios. `root` = entpacktes App-Verzeichnis EINER
    Zone; Original-Wurzel vs. Destination-Wurzel (gepatcht) ist nur „welches Verzeichnis". `zone`
    ist nur ein Label. Descriptor `Lcom/foo/Bar;` -> Datei `<root>/<smali*>/com/foo/Bar.smali`.

Vertrag: `get_class(descriptor) -> Liste[MethodDef] | None` (lazy, Cache-Miss-getrieben).
"""
from __future__ import annotations

import glob
import os
import zipfile

from core.java import smali as Sm
from core.java.objects import JObject, JString


def _dedupe(mds):
    if not mds:
        return None
    seen, out = set(), []
    for md in mds:
        k = (md.cls, md.name, md.sig)
        if k not in seen:
            seen.add(k)
            out.append(md)
    return out or None


class ClassProvider:
    """Basisklasse. Liefert die Methoden einer Klasse bei Bedarf, sonst None."""

    def get_class(self, descriptor):  # pragma: no cover - abstrakt
        raise NotImplementedError

    def get_super(self, descriptor):
        return None

    def get_interfaces(self, descriptor):
        return []

    def has_class(self, descriptor):
        return self.get_class(descriptor) is not None

    def get_declared_methods_meta(self, descriptor):
        return {}


def _extract_declared_methods_from_smali(smali_text):
    meta = {}
    for ln in (smali_text or "").splitlines():
        if ".method" not in ln:
            continue
        m = Sm._METHOD_RE.match(ln)
        if not m:
            continue
        flags = m.group("flags") or ""
        toks = set(flags.split())
        kind = "native" if "native" in toks else ("abstract" if "abstract" in toks else "concrete")
        meta[(m.group("name"), m.group("sig"))] = kind
    return meta


class TextClassProvider(ClassProvider):
    """Klassenquelle aus eingefuegtem Smali-Text (.class oder einzelne .method-Bloecke)."""

    def __init__(self, smali_text):
        self._by_cls = {}
        self._supers = {}
        self._ifaces = {}
        self._decl_meta = {}
        try:
            if ".class" in (smali_text or ""):
                clsname, mds = Sm.parse_class(smali_text)
                sup = Sm.parse_super(smali_text)
                if sup:
                    self._supers[clsname] = sup
                ifaces = Sm.parse_interfaces(smali_text)
                if ifaces:
                    self._ifaces[clsname] = ifaces
                self._decl_meta[clsname] = _extract_declared_methods_from_smali(smali_text)
            else:
                mds = [Sm.parse_method(smali_text)] if smali_text and smali_text.strip() else []
            for md in mds:
                self._by_cls.setdefault(md.cls, []).append(md)
                self._decl_meta.setdefault(md.cls, {}).setdefault((md.name, md.sig), "concrete")
        except Exception:
            pass

    def get_class(self, descriptor):
        return _dedupe(self._by_cls.get(descriptor))

    def get_super(self, descriptor):
        return self._supers.get(descriptor)

    def get_interfaces(self, descriptor):
        return list(self._ifaces.get(descriptor, ()))

    def has_class(self, descriptor):
        return descriptor in self._by_cls or descriptor in self._decl_meta or descriptor in self._supers or descriptor in self._ifaces

    def get_declared_methods_meta(self, descriptor):
        return dict(self._decl_meta.get(descriptor, ()))


class StudioClassProvider(ClassProvider):
    """Klassenquelle aus dem Smali-Baum. `root` = App-Verzeichnis einer Zone (original|patched),
    `smali_dirs` optional explizit (sonst alle `smali*`-Unterordner von root). Lazy + Cache.
    Unterstuetzt ein In-Memory-Patch-Overlay (`self.patches`) fuer Live-Studio-Iteration."""

    def __init__(self, root, smali_dirs=None, zone="original"):
        self.root = root
        self.zone = zone
        self._dirs = smali_dirs
        self._cache = {}
        self._iface_cache = {}
        self.errors = {}   # descriptor -> Fehlertext (Diagnose)
        self.patches = {}  # normierter relpath oder Deskriptor -> kompletter Smali-Text
        self._roots_cache = None
        self._prefix_roots = None
        self._prefix_d3 = {}
        self._root_has_smali_files = None
        self._source_cache = {}
        self._case_mismatch_descs = set()
        self._has_smali_dir_cache = None
        self._dex_index = None
        self._all_descs_cache = None
        self._patch_version = 0
        self._last_patches_sig = ()
        self._decl_meta_cache = {}
        self._has_class_cache = {}

    def _has_any_smali_dir(self):
        if self._has_smali_dir_cache is None:
            self._has_smali_dir_cache = bool(
                self.root and any(os.path.isdir(d) for d in glob.glob(os.path.join(self.root, "smali*")))
            )
        return self._has_smali_dir_cache

    def _current_patches_sig(self):
        return tuple((k, id(v)) for k, v in sorted(self.patches.items())) if self.patches else ()

    def _sync_patches(self):
        psig = self._current_patches_sig()
        if psig != self._last_patches_sig:
            self._last_patches_sig = psig
            self._cache.clear()
            if hasattr(self, "_super_cache"):
                self._super_cache.clear()
            if hasattr(self, "_iface_cache"):
                self._iface_cache.clear()
            if hasattr(self, "_fd_cache"):
                self._fd_cache.clear()
            if hasattr(self, "_decl_meta_cache"):
                self._decl_meta_cache.clear()
            if hasattr(self, "_has_class_cache"):
                self._has_class_cache.clear()
            self._all_descs_cache = None
            self._patch_version = int(getattr(self, "_patch_version", 0)) + 1

    def _roots(self):
        if self._dirs is not None:
            return list(self._dirs)
        if self._roots_cache is None:
            ds = [d for d in sorted(glob.glob(os.path.join(self.root, "smali*"))) if os.path.isdir(d)]
            out = []
            for d in ds:
                sub_cls = [c for c in sorted(glob.glob(os.path.join(d, "classes*"))) if os.path.isdir(c)]
                if sub_cls:
                    out.extend(sub_cls)
                out.append(d)
            self._roots_cache = tuple(out or [self.root])
        return list(self._roots_cache)

    @staticmethod
    def _desc_from_rel(rel):
        r = str(rel or "").replace("\\", "/")
        if not r.endswith(".smali"):
            return None
        parts = r[:-6].split("/")
        if parts and parts[0].startswith("smali"):
            parts = parts[1:]
        if parts and parts[0].startswith("classes") and len(parts) > 1:
            parts = parts[1:]
        return ("L" + "/".join(parts) + ";") if parts else None

    @staticmethod
    def _extract_class_desc(smali_text):
        for ln in (smali_text or "").splitlines():
            st = ln.strip()
            if st.startswith(".class"):
                toks = st.split()
                if toks and toks[-1].startswith("L") and toks[-1].endswith(";"):
                    return toks[-1]
                break
        return None

    def _invalidate(self, descriptor=None):
        self._patch_version = int(getattr(self, "_patch_version", 0)) + 1
        self._last_patches_sig = self._current_patches_sig()
        if descriptor is None:
            self._cache.clear()
            self._source_cache.clear()
            self._roots_cache = None
            self._prefix_roots = None
            self._prefix_d3.clear()
            self._root_has_smali_files = None
            self._all_descs_cache = None
            if hasattr(self, "_super_cache"):
                self._super_cache.clear()
            if hasattr(self, "_iface_cache"):
                self._iface_cache.clear()
            if hasattr(self, "_fd_cache"):
                self._fd_cache.clear()
            if hasattr(self, "_decl_meta_cache"):
                self._decl_meta_cache.clear()
            if hasattr(self, "_has_class_cache"):
                self._has_class_cache.clear()
            if hasattr(self, "_class_ann_cache"):
                self._class_ann_cache.clear()
            return
        self._cache.pop(descriptor, None)
        self._source_cache.pop(descriptor, None)
        if hasattr(self, "_super_cache"):
            self._super_cache.pop(descriptor, None)
        if hasattr(self, "_iface_cache"):
            self._iface_cache.pop(descriptor, None)
        if hasattr(self, "_fd_cache"):
            self._fd_cache.pop(descriptor, None)
        if hasattr(self, "_decl_meta_cache"):
            self._decl_meta_cache.pop(descriptor, None)
        if hasattr(self, "_has_class_cache"):
            self._has_class_cache.pop(descriptor, None)
        if hasattr(self, "_class_ann_cache"):
            self._class_ann_cache.pop(descriptor, None)

    def _ensure_prefix_index(self):
        """Baut bei Multi-DEX (>= 4 Smali-Wurzeln) einen schnellen 2-Ebenen-Verzeichnisindex via scandir."""
        if self._prefix_roots is not None:
            return
        roots = self._roots()
        if len(roots) < 4:
            self._prefix_roots = False
            self._root_has_smali_files = set(roots)
            return
        p2 = {}
        has_top_files = set()
        for rt in roots:
            if not os.path.isdir(rt):
                continue
            try:
                for e1 in os.scandir(rt):
                    if e1.is_dir():
                        d1 = e1.name
                        p2.setdefault(d1, []).append(rt)
                        try:
                            for e2 in os.scandir(e1.path):
                                if e2.is_dir():
                                    p2.setdefault(f"{d1}/{e2.name}", []).append(rt)
                        except OSError:
                            pass
                    elif e1.name.endswith(".smali"):
                        has_top_files.add(rt)
            except OSError:
                pass
        self._prefix_roots = p2
        self._root_has_smali_files = has_top_files

    def _candidate_roots_for(self, parts):
        self._ensure_prefix_index()
        p2 = self._prefix_roots
        if p2 is False:
            return self._roots()
        if len(parts) <= 1:
            return [r for r in self._roots() if r in (self._root_has_smali_files or ())]
        if len(parts) == 2:
            return p2.get(parts[0], ())
        key2 = f"{parts[0]}/{parts[1]}"
        cands2 = p2.get(key2, ())
        if len(parts) >= 4 and len(cands2) > 4:
            d3_map = self._prefix_d3.get(key2)
            if d3_map is None:
                d3_map = {}
                p1, p2_s = parts[0], parts[1]
                for rt in cands2:
                    dp = os.path.join(rt, p1, p2_s)
                    try:
                        for e3 in os.scandir(dp):
                            if e3.is_dir():
                                d3_map.setdefault(e3.name, []).append(rt)
                    except OSError:
                        pass
                self._prefix_d3[key2] = d3_map
            return d3_map.get(parts[2], ())
        return cands2

    def _candidate_files(self, descriptor):
        if not (descriptor.startswith("L") and descriptor.endswith(";")):
            return []
        rel = descriptor[1:-1].split("/")
        roots = self._candidate_roots_for(rel)
        return [os.path.join(d, *rel) + ".smali" for d in roots]

    def _candidate_rels(self, descriptor):
        if not (descriptor.startswith("L") and descriptor.endswith(";")):
            return []
        sub = descriptor[1:-1] + ".smali"
        out = [sub, f"smali/{sub}"]
        for d in self._roots():
            base = os.path.basename(d)
            if base.startswith("smali"):
                out.append(f"{base}/{sub}")
        return out

    def _read_source(self, descriptor):
        """Liefert `(source_text, origin)` fuer `descriptor`, Patch-Overlay hat Vorrang."""
        if self.patches:
            if descriptor in self.patches:
                return self.patches[descriptor], descriptor
            for rel in self._candidate_rels(descriptor):
                if rel in self.patches:
                    return self.patches[rel], rel
            sub = (
                descriptor[1:-1] + ".smali"
                if descriptor.startswith("L") and descriptor.endswith(";")
                else descriptor
            )
            suffix = "/" + sub
            for k, val in list(self.patches.items()):
                norm = str(k).replace("\\", "/")
                if norm.endswith(suffix) or norm == sub:
                    return val, k
        if descriptor in self._source_cache:
            return self._source_cache[descriptor]
        for p in self._candidate_files(descriptor):
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8", errors="replace") as fh:
                        txt = fh.read()
                    # Auf Windows/NTFS (case-insensitive) kann apktool bei R8-Minifizierung eine
                    # andere Gross/Kleinschreibung derselben Pfad-Signatur ueberschreiben; nur exakten Match akzeptieren.
                    actual = self._extract_class_desc(txt)
                    if actual is not None and actual != descriptor:
                        self._case_mismatch_descs.add(descriptor)
                        continue
                    res = (txt, p)
                    self._source_cache[descriptor] = res
                    return res
                except Exception as e:
                    self.errors[descriptor] = "%s: %r" % (p, e)
                    continue
        res = (None, None)
        self._source_cache[descriptor] = res
        return res

    def _find_apk_path(self):
        if not self.root:
            return None
        search_dirs = [self.root]
        parent = os.path.dirname(os.path.abspath(self.root))
        if parent and parent not in search_dirs and os.path.isdir(parent):
            search_dirs.append(parent)
        for d in search_dirs:
            for name in ("merged_base.apk", "base.apk"):
                cand = os.path.join(d, name)
                if os.path.isfile(cand):
                    return cand
        for d in search_dirs:
            try:
                for cand in sorted(glob.glob(os.path.join(d, "*.apk"))):
                    if os.path.isfile(cand):
                        return cand
            except Exception:
                pass
        return None

    def _ensure_dex_index(self):
        """Faengt NTFS-Case-Kollisionen ab: baut bei Bedarf einen case-sensitiven DEX-Index aus der APK."""
        if self._dex_index is not None:
            return self._dex_index
        idx = {}
        apk_path = self._find_apk_path()
        if apk_path:
            try:
                from core.java.dex import DexFile
                with zipfile.ZipFile(apk_path, "r") as zf:
                    dex_names = sorted(
                        (n for n in zf.namelist() if n.startswith("classes") and n.endswith(".dex")),
                        key=lambda n: (0 if n == "classes.dex" else 1, len(n), n),
                    )
                    for dn in dex_names:
                        df = DexFile(zf.read(dn))
                        for cd in df.class_defs():
                            idx.setdefault(cd["name"], (df, cd))
            except Exception as e:
                self.errors["__dex_index__"] = f"{apk_path}: {e!r}"
        self._dex_index = idx
        return idx

    def all_class_descriptors(self):
        """Liefert alle bekannten Klassen-Deskriptoren (case-sensitiv aus APK-DEX, sonst Smali-Baum + Patches)."""
        self._sync_patches()
        if self._all_descs_cache is not None:
            return self._all_descs_cache
        descs = set(self._ensure_dex_index().keys())
        if not descs:
            for root_dir in self._roots():
                if not os.path.isdir(root_dir):
                    continue
                for dirpath, _dirnames, filenames in os.walk(root_dir):
                    for fn in filenames:
                        if fn.endswith(".smali"):
                            full = os.path.join(dirpath, fn)
                            try:
                                rel = os.path.relpath(full, root_dir).replace("\\", "/")
                                if rel.endswith(".smali"):
                                    d = "L" + rel[:-6] + ";"
                                    descs.add(d)
                            except Exception:
                                pass
        for k in (self.patches or {}):
            ks = str(k or "")
            if ks.startswith("L") and ks.endswith(";"):
                descs.add(ks)
        out = tuple(sorted(descs))
        self._all_descs_cache = out
        return out

    def get_source(self, descriptor):
        """Kompletter Smali-Quelltext fuer `descriptor` (inkl. Live-Patch-Overlay) oder None."""
        src, _origin = self._read_source(descriptor)
        return src

    def set_patch(self, rel_or_desc, smali_source):
        """Hinterlegt ein In-Memory-Overlay fuer `rel_or_desc` und invalidiert Caches."""
        key = str(rel_or_desc or "").replace("\\", "/")
        if not key:
            return None
        self.patches[key] = smali_source
        desc = key if (key.startswith("L") and key.endswith(";")) else (
            self._extract_class_desc(smali_source) or self._desc_from_rel(key)
        )
        if desc:
            self.patches[desc] = smali_source
            self._invalidate(desc)
        else:
            self._patch_version = int(getattr(self, "_patch_version", 0)) + 1
            self._source_cache.clear()
        return desc

    def clear_patches(self):
        self.patches.clear()
        self._invalidate(None)

    def apply_smali_patches(self, patches_list):
        """Wendet Session-Patches (`smali` / `new_file`) in-memory im Provider an. Rueckgabe: Anzahl."""
        from core.java.sandbox_patch import apply_smali_patches as _apply_text
        applied = 0
        for p in list(patches_list or ()):
            if not isinstance(p, dict):
                continue
            ptype = (p.get("type") or p.get("scope") or "smali").lower()
            rel = str(p.get("file") or "").replace("\\", "/")
            if not rel:
                continue
            if ptype == "new_file" or p.get("scope") == "new_file":
                txt = p.get("edit", "")
                if txt:
                    self.set_patch(rel, txt)
                    applied += 1
                continue
            if ptype in ("hex", "lib_replace"):
                continue
            desc = self._desc_from_rel(rel)
            base_src = None
            if desc:
                base_src = self.get_source(desc)
            if base_src is None:
                cand = os.path.join(self.root, rel) if self.root else ""
                if cand and os.path.isfile(cand):
                    with open(cand, encoding="utf-8", errors="replace") as fh:
                        base_src = fh.read()
            if base_src is None and rel in self.patches:
                base_src = self.patches[rel]
            if base_src is None:
                continue
            patched_src, n = _apply_text(base_src, [p], file=rel)
            if n:
                self.set_patch(rel, patched_src)
                applied += 1
        return applied

    def get_class(self, descriptor):
        self._sync_patches()
        if descriptor in self._cache:
            return self._cache[descriptor]
        mds = None
        src, origin = self._read_source(descriptor)
        if src is not None:
            try:
                _clsname, parsed = Sm.parse_class(src)
                mds = _dedupe(parsed)
            except Exception as e:
                self.errors[descriptor] = "%s: %r" % (origin or descriptor, e)
        if mds is None and src is None and (descriptor in self._case_mismatch_descs or not self._has_any_smali_dir()):
            ent = self._ensure_dex_index().get(descriptor)
            if ent is not None:
                try:
                    from core.java.dex_code import decode_code
                    df, cd = ent
                    decoded = []
                    for m in df.class_methods(cd):
                        if m.code_off and not m.is_native and not m.is_abstract:
                            ci = df.code_item(m.code_off)
                            if ci is not None:
                                decoded.append(decode_code(df, ci, m.cls, m.name, m.sig, m.access))
                    mds = _dedupe(decoded)
                except Exception as e:
                    self.errors[descriptor] = "dex:%s: %r" % (descriptor, e)
        self._cache[descriptor] = mds
        return mds

    def get_super(self, descriptor):
        """Superklasse der Klasse (.super). Lazy + Cache; None wenn unbekannt."""
        self._sync_patches()
        sc = getattr(self, "_super_cache", None)
        if sc is None:
            sc = self._super_cache = {}
        if descriptor in sc:
            return sc[descriptor]
        out = None
        src, _origin = self._read_source(descriptor)
        if src is not None:
            try:
                out = Sm.parse_super(src)
            except Exception:
                out = None
        if out is None and (descriptor in self._case_mismatch_descs or not self._has_any_smali_dir()):
            ent = self._ensure_dex_index().get(descriptor)
            if ent is not None:
                out = ent[1].get("super")
        sc[descriptor] = out
        return out

    def get_interfaces(self, descriptor):
        """Implementierte Interface-Deskriptoren (.implements). Lazy + Cache."""
        self._sync_patches()
        ic = getattr(self, "_iface_cache", None)
        if ic is None:
            ic = self._iface_cache = {}
        if descriptor in ic:
            return list(ic[descriptor])
        out = []
        src, _origin = self._read_source(descriptor)
        if src is not None:
            try:
                out = Sm.parse_interfaces(src)
            except Exception:
                out = []
        if not out and src is None and (descriptor in self._case_mismatch_descs or not self._has_any_smali_dir()):
            ent = self._ensure_dex_index().get(descriptor)
            if ent is not None:
                out = list(ent[1].get("interfaces") or ())
        ic[descriptor] = out
        return list(out)

    def get_field_defaults(self, descriptor):
        """Statische Feld-Defaults der Klasse (Dalvik: vor <clinit> gesetzt). Lazy + Cache."""
        self._sync_patches()
        fd = getattr(self, "_fd_cache", None)
        if fd is None:
            fd = self._fd_cache = {}
        if descriptor in fd:
            return fd[descriptor]
        out = {}
        src, _origin = self._read_source(descriptor)
        if src is not None:
            try:
                out = Sm.parse_field_defaults(src)
            except Exception:
                out = {}
        elif descriptor in self._case_mismatch_descs or not self._has_any_smali_dir():
            ent = self._ensure_dex_index().get(descriptor)
            if ent is not None:
                try:
                    raw = ent[0].static_field_values(ent[1])
                    for k, v in raw.items():
                        if isinstance(v, tuple) and len(v) == 2:
                            kind, val = v
                            if kind == "string":
                                out[k] = JString(val)
                            elif kind == "type":
                                nm = val[1:-1].replace("/", ".") if (val.startswith("L") and val.endswith(";")) else val
                                out[k] = JObject("Ljava/lang/Class;", {"name": nm, "descriptor": val})
                            else:
                                out[k] = val
                        else:
                            out[k] = v
                except Exception:
                    out = {}
        fd[descriptor] = out
        return out

    def has_class(self, descriptor):
        if not descriptor or not (isinstance(descriptor, str) and descriptor.startswith("L") and descriptor.endswith(";")):
            return False
        self._sync_patches()
        hc = getattr(self, "_has_class_cache", None)
        if hc is None:
            hc = self._has_class_cache = {}
        if descriptor in hc:
            return hc[descriptor]
        src, _ = self._read_source(descriptor)
        if src is not None:
            hc[descriptor] = True
            return True
        if descriptor in self._case_mismatch_descs or not self._has_any_smali_dir():
            if descriptor in self._ensure_dex_index():
                hc[descriptor] = True
                return True
        hc[descriptor] = False
        return False

    def get_declared_methods_meta(self, descriptor):
        self._sync_patches()
        dm = getattr(self, "_decl_meta_cache", None)
        if dm is None:
            dm = self._decl_meta_cache = {}
        if descriptor in dm:
            return dm[descriptor]
        meta = {}
        src, _ = self._read_source(descriptor)
        if src is not None:
            meta = _extract_declared_methods_from_smali(src)
        elif descriptor in self._case_mismatch_descs or not self._has_any_smali_dir():
            ent = self._ensure_dex_index().get(descriptor)
            if ent is not None:
                try:
                    df, cd = ent
                    for m in df.class_methods(cd):
                        kind = "native" if m.is_native else ("abstract" if m.is_abstract else "concrete")
                        meta[(m.name, m.sig)] = kind
                except Exception:
                    meta = {}
        dm[descriptor] = meta
        return meta

    def get_class_annotations(self, descriptor):
        """Klassen-Annotationen, generische Signatur und AnnotationDefault (lazy + cached)."""
        self._sync_patches()
        ca = getattr(self, "_class_ann_cache", None)
        if ca is None:
            ca = self._class_ann_cache = {}
        if descriptor in ca:
            return ca[descriptor]
        out = {"annotations": [], "generic_signature": None, "annotation_defaults": {}}
        src, _ = self._read_source(descriptor)
        if src is not None:
            try:
                out = Sm.parse_class_annotations(src)
            except Exception:
                pass
        ca[descriptor] = out
        return out
