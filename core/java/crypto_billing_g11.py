# -*- coding: utf-8 -*-
"""core.java.crypto_billing_g11 — G11: Vollstaendige JCA-Kryptographie, EncryptedSharedPreferences & Billing/Integrity-Seams."""
from __future__ import annotations

import hashlib
import hmac
import struct
from typing import Any, Dict, List, Optional

from core.java.objects import JArray, JObject, JString

_MD_ALGOS = {
    "md5": "md5",
    "sha-1": "sha1",
    "sha1": "sha1",
    "sha-256": "sha256",
    "sha256": "sha256",
    "sha-384": "sha384",
    "sha384": "sha384",
    "sha-512": "sha512",
    "sha512": "sha512",
}


def _txt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, JString):
        return v.text or ""
    if isinstance(v, JObject) and "text" in v.fields:
        return str(v.fields["text"] or "")
    return str(v)


def _bytes_from(v: Any) -> bytes:
    if v is None:
        return b""
    data = getattr(v, "data", None)
    if data is not None:
        return bytes(int(x) & 0xFF for x in data)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    return b""


def _get_billing_state(stubs: Any) -> Dict[str, Any]:
    return stubs.__dict__.setdefault("_billing_state", {
        "pro_override": False,
        "entitled_products": ["pro_monthly"],
        "available_products": ["pro_monthly", "pro_yearly"],
        "response_code": 0,
        "purchases": [],
    })


def set_billing_pro_override(stubs: Any, enabled: bool, products: Optional[List[str]] = None) -> Dict[str, Any]:
    st = _get_billing_state(stubs)
    st["pro_override"] = bool(enabled)
    if products is not None:
        st["entitled_products"] = [str(p) for p in products if p]
    return st


def _make_purchase_obj(product_id: str) -> JObject:
    pid = str(product_id or "pro_monthly")
    tok = f"mock_token_{pid}"
    raw_json = f'{{"productId":"{pid}","purchaseToken":"{tok}","purchaseState":0,"acknowledged":true}}'
    return JObject("Lcom/android/billingclient/api/Purchase;", {
        "_product_id": pid,
        "_token": tok,
        "_json": raw_json,
        "_state": 1,   # PURCHASED = 1
        "_ack": 1,
    })


def install_g11_stubs(stubs: Any) -> None:
    """Registriert JCA Crypto (Digest/Hmac/PBKDF2/Signature), EncryptedSharedPreferences & Billing/Integrity."""
    if stubs is None or getattr(stubs, "_g11_installed", False):
        return
    stubs._g11_installed = True
    stubs.__dict__.setdefault("_crypto_log", [])
    _get_billing_state(stubs)

    def _add(cls: str, name: str, sig: str, fn) -> None:
        if (cls, name, sig) not in stubs._stubs:
            stubs.register(cls, name, sig, fn)

    # ---- 1. MessageDigest ---------------------------------------------------
    MD = "Ljava/security/MessageDigest;"

    def _md_new(algo: str) -> JObject:
        norm = _MD_ALGOS.get(algo.strip().lower(), "sha256")
        return JObject(MD, {"_algo": norm, "_h": hashlib.new(norm)})

    _add(MD, "getInstance", f"(Ljava/lang/String;){MD}", lambda a: _md_new(_txt(a[0]) if a else "SHA-256"))
    _add(MD, "update", "([B)V", lambda a: a[0].fields["_h"].update(_bytes_from(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(MD, "update", "([BII)V", lambda a: a[0].fields["_h"].update(_bytes_from(a[1])[int(a[2]):int(a[2]) + int(a[3])]) if len(a) > 3 and isinstance(a[0], JObject) else None)
    _add(MD, "update", "(B)V", lambda a: a[0].fields["_h"].update(bytes((int(a[1]) & 0xFF,))) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(MD, "digest", "()[B", lambda a: JArray("[B", list(a[0].fields["_h"].digest())) if a and isinstance(a[0], JObject) else JArray("[B", []))
    _add(MD, "digest", "([B)[B", lambda a: (a[0].fields["_h"].update(_bytes_from(a[1])), JArray("[B", list(a[0].fields["_h"].digest())))[1] if len(a) > 1 and isinstance(a[0], JObject) else JArray("[B", []))
    _add(MD, "reset", "()V", lambda a: a[0].fields.__setitem__("_h", hashlib.new(a[0].fields.get("_algo", "sha256"))) if a and isinstance(a[0], JObject) else None)

    # ---- 2. Mac / Hmac & SecretKeySpec & PBKDF2 -----------------------------
    SKS = "Ljavax/crypto/spec/SecretKeySpec;"

    def _sks_init(a):
        if len(a) >= 3 and isinstance(a[0], JObject):
            raw_k = _bytes_from(a[1])
            if len(a) >= 5:
                off, ln = int(a[2]), int(a[3])
                raw_k = raw_k[off:off + ln]
                alg = _txt(a[4])
            else:
                alg = _txt(a[2]) if len(a) > 2 else "AES"
            a[0].fields.update({"_key": raw_k, "_key_bytes": raw_k, "_algo": alg or "AES"})
            return a[0]
        return None

    _add(SKS, "<init>", "([BLjava/lang/String;)V", _sks_init)
    _add(SKS, "<init>", "([BIILjava/lang/String;)V", _sks_init)
    _add(SKS, "getEncoded", "()[B", lambda a: JArray("[B", list(a[0].fields.get("_key", b""))) if a and isinstance(a[0], JObject) else JArray("[B", []))
    _add(SKS, "getAlgorithm", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_algo", "AES")) if a and isinstance(a[0], JObject) else JString("AES"))
    _add(SKS, "getFormat", "()Ljava/lang/String;", lambda a: JString("RAW"))

    MAC = "Ljavax/crypto/Mac;"
    _add(MAC, "getInstance", f"(Ljava/lang/String;){MAC}", lambda a: JObject(MAC, {"_algo": _txt(a[0]) if a else "HmacSHA256", "_buf": bytearray(), "_key": b""}))

    def _mac_init(a):
        if len(a) > 1 and isinstance(a[0], JObject):
            kobj = a[1]
            kb = kobj.fields.get("_key", b"") if isinstance(kobj, JObject) else _bytes_from(kobj)
            a[0].fields["_key"] = bytes(kb or b"\x00")
            a[0].fields["_buf"] = bytearray()
        return None

    def _mac_algo_name(raw: str) -> str:
        low = raw.lower()
        if "512" in low:
            return "sha512"
        if "384" in low:
            return "sha384"
        if "1" in low and "256" not in low:
            return "sha1"
        if "md5" in low:
            return "md5"
        return "sha256"

    _add(MAC, "init", "(Ljava/security/Key;)V", _mac_init)
    _add(MAC, "update", "([B)V", lambda a: a[0].fields.setdefault("_buf", bytearray()).extend(_bytes_from(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(MAC, "doFinal", "()[B", lambda a: JArray("[B", list(hmac.new(a[0].fields.get("_key", b""), bytes(a[0].fields.get("_buf", b"")), _mac_algo_name(a[0].fields.get("_algo", "HmacSHA256"))).digest())) if a and isinstance(a[0], JObject) else JArray("[B", []))
    _add(MAC, "doFinal", "([B)[B", lambda a: (a[0].fields.setdefault("_buf", bytearray()).extend(_bytes_from(a[1])), JArray("[B", list(hmac.new(a[0].fields.get("_key", b""), bytes(a[0].fields.get("_buf", b"")), _mac_algo_name(a[0].fields.get("_algo", "HmacSHA256"))).digest())))[1] if len(a) > 1 and isinstance(a[0], JObject) else JArray("[B", []))

    PBE = "Ljavax/crypto/spec/PBEKeySpec;"
    _add(PBE, "<init>", "([C[BII)V", lambda a: a[0].fields.update({"_pw": "".join(chr(int(c)) for c in (getattr(a[1], "data", ()) or ())), "_salt": _bytes_from(a[2]), "_iter": int(a[3]), "_len": int(a[4])}) if len(a) > 4 and isinstance(a[0], JObject) else None)
    SKF = "Ljavax/crypto/SecretKeyFactory;"
    _add(SKF, "getInstance", f"(Ljava/lang/String;){SKF}", lambda a: JObject(SKF, {"_algo": _txt(a[0]) if a else "PBKDF2WithHmacSHA256"}))

    def _skf_gen(a):
        spec = a[1] if len(a) > 1 and isinstance(a[1], JObject) else None
        pw = (spec.fields.get("_pw", "") if spec else "").encode("utf-8")
        salt = (spec.fields.get("_salt", b"salt") if spec else b"salt")
        iters = max(1, min(100_000, int(spec.fields.get("_iter", 1000)) if spec else 1000))
        dklen = max(1, int(spec.fields.get("_len") or spec.fields.get("_bits") or 256) if spec else 256) // 8
        algo = "sha1" if (a and "sha1" in a[0].fields.get("_algo", "").lower()) else "sha256"
        dk = hashlib.pbkdf2_hmac(algo, pw, salt, iters, dklen=dklen)
        return JObject(SKS, {"_key": dk, "_key_bytes": dk, "_algo": "PBKDF2"})

    _add(SKF, "generateSecret", "(Ljava/security/spec/KeySpec;)Ljavax/crypto/SecretKey;", _skf_gen)

    # ---- 3. Echte KeyPairGenerator, KeyFactory & Signature (RSA / ECDSA) ----
    KPG = "Ljava/security/KeyPairGenerator;"
    KP = "Ljava/security/KeyPair;"
    KF = "Ljava/security/KeyFactory;"
    X509S = "Ljava/security/spec/X509EncodedKeySpec;"
    PKCS8S = "Ljava/security/spec/PKCS8EncodedKeySpec;"
    PRIVK = "Ljava/security/PrivateKey;"
    PUBK = "Ljava/security/PublicKey;"
    SIG = "Ljava/security/Signature;"

    def _raise_jca_g11(msg: str) -> None:
        from core.java.dalvik import DalvikException
        raise DalvikException(msg)

    _add(X509S, "<init>", "([B)V", lambda a: a[0].fields.update({"_der": _bytes_from(a[1])}) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(X509S, "getEncoded", "()[B", lambda a: JArray("[B", list(a[0].fields.get("_der", b""))) if a and isinstance(a[0], JObject) else JArray("[B", []))
    _add(PKCS8S, "<init>", "([B)V", lambda a: a[0].fields.update({"_der": _bytes_from(a[1])}) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(PKCS8S, "getEncoded", "()[B", lambda a: JArray("[B", list(a[0].fields.get("_der", b""))) if a and isinstance(a[0], JObject) else JArray("[B", []))

    for _kc in (PRIVK, PUBK):
        _add(_kc, "getEncoded", "()[B", lambda a: JArray("[B", list(a[0].fields.get("_der_encoded", b""))) if a and isinstance(a[0], JObject) else JArray("[B", []))
        _add(_kc, "getAlgorithm", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_algo", "RSA")) if a and isinstance(a[0], JObject) else JString("RSA"))

    _add(KPG, "getInstance", f"(Ljava/lang/String;){KPG}", lambda a: JObject(KPG, {"_algo": _txt(a[0]) if a else "RSA", "_key_size": 0}))
    _add(KPG, "getInstance", f"(Ljava/lang/String;Ljava/lang/String;){KPG}", lambda a: JObject(KPG, {"_algo": _txt(a[0]) if a else "RSA", "_key_size": 0}))
    _add(KPG, "initialize", "(I)V", lambda a: a[0].fields.update({"_key_size": int(a[1])}) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(KPG, "initialize", "(ILjava/security/SecureRandom;)V", lambda a: a[0].fields.update({"_key_size": int(a[1])}) if len(a) > 1 and isinstance(a[0], JObject) else None)

    def _wrap_asym_pair(priv_key, algo_label: str) -> JObject:
        from cryptography.hazmat.primitives import serialization
        pub_key = priv_key.public_key()
        priv_der = priv_key.private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        pub_der = pub_key.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        priv_obj = JObject(PRIVK, {"_algo": algo_label, "_crypto_key": priv_key, "_der_encoded": priv_der})
        pub_obj = JObject(PUBK, {"_algo": algo_label, "_crypto_key": pub_key, "_der_encoded": pub_der})
        return JObject(KP, {"_priv": priv_obj, "_pub": pub_obj})

    def _kpg_gen(a):
        from cryptography.hazmat.primitives.asymmetric import ec, rsa
        algo = (a[0].fields.get("_algo", "RSA") if a and isinstance(a[0], JObject) else "RSA").upper()
        ksz = int(a[0].fields.get("_key_size", 0) or 0) if a and isinstance(a[0], JObject) else 0
        if "EC" in algo:
            if ksz == 384:
                curve = ec.SECP384R1()
            elif ksz in (512, 521):
                curve = ec.SECP521R1()
            else:
                curve = ec.SECP256R1()
            return _wrap_asym_pair(ec.generate_private_key(curve), "EC")
        return _wrap_asym_pair(rsa.generate_private_key(public_exponent=65537, key_size=(ksz if ksz >= 1024 else 2048)), "RSA")

    _add(KPG, "generateKeyPair", f"(){KP}", _kpg_gen)
    _add(KPG, "genKeyPair", f"(){KP}", _kpg_gen)
    _add(KP, "getPrivate", f"(){PRIVK}", lambda a: a[0].fields.get("_priv") if a and isinstance(a[0], JObject) else None)
    _add(KP, "getPublic", f"(){PUBK}", lambda a: a[0].fields.get("_pub") if a and isinstance(a[0], JObject) else None)

    _add(KF, "getInstance", f"(Ljava/lang/String;){KF}", lambda a: JObject(KF, {"_algo": _txt(a[0]) if a else "RSA"}))
    _add(KF, "getInstance", f"(Ljava/lang/String;Ljava/lang/String;){KF}", lambda a: JObject(KF, {"_algo": _txt(a[0]) if a else "RSA"}))

    def _kf_gen_pub(a):
        from cryptography.hazmat.primitives import serialization
        if len(a) < 2 or not isinstance(a[1], JObject):
            _raise_jca_g11("java.security.spec.InvalidKeySpecException: Missing X509EncodedKeySpec")
        der = a[1].fields.get("_der") or _bytes_from(a[1].fields.get("_encoded"))
        try:
            pub = serialization.load_der_public_key(bytes(der))
        except Exception as exc:
            _raise_jca_g11(f"java.security.spec.InvalidKeySpecException: {exc}")
        algo = a[0].fields.get("_algo", "RSA") if isinstance(a[0], JObject) else "RSA"
        return JObject(PUBK, {"_algo": algo, "_crypto_key": pub, "_der_encoded": bytes(der)})

    def _kf_gen_priv(a):
        from cryptography.hazmat.primitives import serialization
        if len(a) < 2 or not isinstance(a[1], JObject):
            _raise_jca_g11("java.security.spec.InvalidKeySpecException: Missing PKCS8EncodedKeySpec")
        der = a[1].fields.get("_der") or _bytes_from(a[1].fields.get("_encoded"))
        try:
            priv = serialization.load_der_private_key(bytes(der), password=None)
        except Exception as exc:
            _raise_jca_g11(f"java.security.spec.InvalidKeySpecException: {exc}")
        algo = a[0].fields.get("_algo", "RSA") if isinstance(a[0], JObject) else "RSA"
        return JObject(PRIVK, {"_algo": algo, "_crypto_key": priv, "_der_encoded": bytes(der)})

    _add(KF, "generatePublic", f"(Ljava/security/spec/KeySpec;){PUBK}", _kf_gen_pub)
    _add(KF, "generatePrivate", f"(Ljava/security/spec/KeySpec;){PRIVK}", _kf_gen_priv)

    def _sig_hash_and_kind(algo: str):
        from cryptography.hazmat.primitives import hashes
        low = str(algo or "SHA256withRSA").lower().replace("-", "")
        if "sha512" in low:
            h = hashes.SHA512()
        elif "sha384" in low:
            h = hashes.SHA384()
        elif "sha1" in low:
            h = hashes.SHA1()
        else:
            h = hashes.SHA256()
        kind = "ECDSA" if "ecdsa" in low else "RSA"
        return kind, h

    def _extract_crypto_key(kobj: Any, need_private: bool):
        from cryptography.hazmat.primitives import serialization
        if not isinstance(kobj, JObject):
            return None
        ck = kobj.fields.get("_crypto_key")
        if ck is not None:
            return ck
        der = kobj.fields.get("_der_encoded") or kobj.fields.get("_key_bytes") or kobj.fields.get("_key")
        if isinstance(der, (bytes, bytearray)) and der:
            try:
                return serialization.load_der_private_key(bytes(der), password=None) if need_private else serialization.load_der_public_key(bytes(der))
            except Exception:
                return None
        return None

    def _sig_get(a):
        algo = _txt(a[0]) if a else "SHA256withRSA"
        return JObject(SIG, {"_algo": algo, "_buf": bytearray()})

    _add(SIG, "getInstance", f"(Ljava/lang/String;){SIG}", _sig_get)
    _add(SIG, "getInstance", f"(Ljava/lang/String;Ljava/lang/String;){SIG}", _sig_get)
    _add(SIG, "initSign", "(Ljava/security/PrivateKey;)V", lambda a: a[0].fields.update({"_key": a[1], "_buf": bytearray()}) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(SIG, "initVerify", "(Ljava/security/PublicKey;)V", lambda a: a[0].fields.update({"_key": a[1], "_buf": bytearray()}) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(SIG, "update", "([B)V", lambda a: a[0].fields.setdefault("_buf", bytearray()).extend(_bytes_from(a[1])) if len(a) > 1 and isinstance(a[0], JObject) else None)
    _add(SIG, "update", "([BII)V", lambda a: a[0].fields.setdefault("_buf", bytearray()).extend(_bytes_from(a[1])[int(a[2]):int(a[2]) + int(a[3])]) if len(a) > 3 and isinstance(a[0], JObject) else None)
    _add(SIG, "update", "(B)V", lambda a: a[0].fields.setdefault("_buf", bytearray()).extend(bytes((int(a[1]) & 0xFF,))) if len(a) > 1 and isinstance(a[0], JObject) else None)

    def _sig_sign(a):
        from cryptography.hazmat.primitives.asymmetric import ec, padding as asym_pad
        if not a or not isinstance(a[0], JObject):
            return JArray("[B", [])
        priv = _extract_crypto_key(a[0].fields.get("_key"), need_private=True)
        if priv is None:
            _raise_jca_g11("java.security.InvalidKeyException: Signature.sign requires a valid PrivateKey")
        kind, h = _sig_hash_and_kind(a[0].fields.get("_algo", "SHA256withRSA"))
        msg = bytes(a[0].fields.get("_buf") or b"")
        a[0].fields["_buf"] = bytearray()
        if kind == "ECDSA":
            raw_sig = priv.sign(msg, ec.ECDSA(h))
        else:
            raw_sig = priv.sign(msg, asym_pad.PKCS1v15(), h)
        return JArray("[B", list(raw_sig))

    def _sig_verify(a):
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric import ec, padding as asym_pad
        if len(a) < 2 or not isinstance(a[0], JObject):
            return 0
        pub = _extract_crypto_key(a[0].fields.get("_key"), need_private=False)
        if pub is None:
            _raise_jca_g11("java.security.InvalidKeyException: Signature.verify requires a valid PublicKey")
        if hasattr(pub, "public_key"):
            pub = pub.public_key()
        sig_bytes = _bytes_from(a[1])
        if len(a) >= 4:
            sig_bytes = sig_bytes[int(a[2]):int(a[2]) + int(a[3])]
        kind, h = _sig_hash_and_kind(a[0].fields.get("_algo", "SHA256withRSA"))
        msg = bytes(a[0].fields.get("_buf") or b"")
        a[0].fields["_buf"] = bytearray()
        try:
            if kind == "ECDSA":
                pub.verify(sig_bytes, msg, ec.ECDSA(h))
            else:
                pub.verify(sig_bytes, msg, asym_pad.PKCS1v15(), h)
            return 1
        except InvalidSignature:
            return 0
        except Exception:
            return 0

    _add(SIG, "sign", "()[B", _sig_sign)
    _add(SIG, "verify", "([B)Z", _sig_verify)
    _add(SIG, "verify", "([BII)Z", _sig_verify)

    # ---- 4. EncryptedSharedPreferences & MasterKey (Schritt 4f: abgeklemmt -> APK-Tink-DEX laeuft) ----
    MK = "Landroidx/security/crypto/MasterKey;"

    # ---- 5. Google Play Billing & Integrity Seams ---------------------------
    BC = "Lcom/android/billingclient/api/BillingClient;"
    BCB = "Lcom/android/billingclient/api/BillingClient$Builder;"
    BR = "Lcom/android/billingclient/api/BillingResult;"
    BP = "Lcom/android/billingclient/api/Purchase;"

    def _cur_br() -> JObject:
        st = _get_billing_state(stubs)
        return JObject(BR, {"_code": int(st.get("response_code", 0)), "_msg": "OK"})

    _add(BR, "getResponseCode", "()I", lambda a: int(a[0].fields.get("_code", 0)) if a and isinstance(a[0], JObject) else 0)
    _add(BR, "getDebugMessage", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_msg", "") if a and isinstance(a[0], JObject) else ""))
    _add(BP, "getPurchaseState", "()I", lambda a: int(a[0].fields.get("_state", 1)) if a and isinstance(a[0], JObject) else 1)
    _add(BP, "isAcknowledged", "()Z", lambda a: 1 if (a and isinstance(a[0], JObject) and a[0].fields.get("_ack", 1)) else 0)
    _add(BP, "getPurchaseToken", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_token", "") if a and isinstance(a[0], JObject) else ""))
    _add(BP, "getOriginalJson", "()Ljava/lang/String;", lambda a: JString(a[0].fields.get("_json", "{}") if a and isinstance(a[0], JObject) else "{}"))
    _add(BP, "getProducts", "()Ljava/util/List;", lambda a: JObject("Ljava/util/ArrayList;", {"__items": [JString(a[0].fields.get("_product_id", "pro_monthly"))] if a and isinstance(a[0], JObject) else []}))
    _add(BP, "getSkus", "()Ljava/util/ArrayList;", lambda a: JObject("Ljava/util/ArrayList;", {"__items": [JString(a[0].fields.get("_product_id", "pro_monthly"))] if a and isinstance(a[0], JObject) else []}))

    _add(BC, "newBuilder", f"(Landroid/content/Context;){BCB}", lambda a: JObject(BCB, {}))
    _add(BCB, "setListener", f"(Lcom/android/billingclient/api/PurchasesUpdatedListener;){BCB}", lambda a: (a[0].fields.__setitem__("_listener", a[1]), a[0])[1])
    _add(BCB, "enablePendingPurchases", f"(){BCB}", lambda a: a[0] if a else None)
    def _build_bc(a):
        cli = JObject(BC, {"_listener": a[0].fields.get("_listener") if a and isinstance(a[0], JObject) else None, "_ready": False})
        stubs.__dict__.setdefault("_billing_clients", []).append(cli)
        return cli

    _add(BCB, "build", f"(){BC}", _build_bc)
    _add(BC, "isReady", "()Z", lambda a: 1 if (a and isinstance(a[0], JObject) and a[0].fields.get("_ready", True)) else 0)

    def _bc_start(a):
        if a and isinstance(a[0], JObject):
            a[0].fields["_ready"] = True
        listener = a[1] if len(a) > 1 else None
        vm_cur = getattr(stubs, "vm", None)
        if isinstance(listener, JObject) and vm_cur is not None and hasattr(vm_cur, "invoke_virtual"):
            try:
                vm_cur.invoke_virtual(listener, "onBillingSetupFinished", f"({BR})V", (listener, _cur_br()))
            except Exception:
                pass
        return None

    def _bc_query_purchases(a):
        st = _get_billing_state(stubs)
        plist = [_make_purchase_obj(pid) for pid in (st.get("entitled_products") or ())] if st.get("pro_override") else []
        jlist = JObject("Ljava/util/ArrayList;", {"__items": plist})
        cb = a[2] if len(a) > 2 else None
        vm_cur = getattr(stubs, "vm", None)
        if isinstance(cb, JObject) and vm_cur is not None and hasattr(vm_cur, "invoke_virtual"):
            try:
                vm_cur.invoke_virtual(cb, "onQueryPurchasesResponse", f"({BR}Ljava/util/List;)V", (cb, _cur_br(), jlist))
            except Exception:
                pass
        return None

    _add(BC, "startConnection", "(Lcom/android/billingclient/api/BillingClientStateListener;)V", _bc_start)
    _add(BC, "queryPurchasesAsync", "(Lcom/android/billingclient/api/QueryPurchasesParams;Lcom/android/billingclient/api/PurchasesResponseListener;)V", _bc_query_purchases)
    _add(BC, "queryPurchasesAsync", "(Ljava/lang/String;Lcom/android/billingclient/api/PurchasesResponseListener;)V", _bc_query_purchases)
    _add(BC, "acknowledgePurchase", "(Lcom/android/billingclient/api/AcknowledgePurchaseParams;Lcom/android/billingclient/api/AcknowledgePurchaseResponseListener;)V",
         lambda a: getattr(stubs, "vm", None).invoke_virtual(a[2], "onAcknowledgePurchaseResponse", f"({BR})V", (a[2], _cur_br())) if len(a) > 2 and isinstance(a[2], JObject) and getattr(stubs, "vm", None) else None)
    _add(BC, "launchBillingFlow", f"(Landroid/app/Activity;Lcom/android/billingclient/api/BillingFlowParams;){BR}",
         lambda a: _cur_br())

    # Play Integrity
    IM = "Lcom/google/android/play/core/integrity/IntegrityManager;"
    IMF = "Lcom/google/android/play/core/integrity/IntegrityManagerFactory;"
    _add(IMF, "create", f"(Landroid/content/Context;){IM}", lambda a: JObject(IM, {}))
    _add(IM, "requestIntegrityToken", "(Lcom/google/android/play/core/integrity/IntegrityTokenRequest;)Lcom/google/android/gms/tasks/Task;",
         lambda a: JObject("Lcom/google/android/gms/tasks/Task;", {"$done": True, "$res": JObject("Lcom/google/android/play/core/integrity/IntegrityTokenResponse;", {"token": JString("mock-play-integrity-jwt")})}))
    _add("Lcom/google/android/play/core/integrity/IntegrityTokenResponse;", "token", "()Ljava/lang/String;",
         lambda a: a[0].fields.get("token", JString("mock-play-integrity-jwt")) if a and isinstance(a[0], JObject) else JString("mock-play-integrity-jwt"))
