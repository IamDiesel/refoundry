# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4b: Echte JCA-Kryptographie gegen Standard-NIST-/cryptography-Vektoren."""
from __future__ import annotations

import os
import sys

import pytest
from cryptography.hazmat.primitives import hashes, padding as sym_pad, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding as asym_pad, rsa
from cryptography.hazmat.primitives.ciphers import Cipher as PyCipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.java.crypto_billing_g11 import install_g11_stubs
from core.java.dalvik import DalvikException
from core.java.dex_loader import AndroidStubs
from core.java.objects import JArray, JObject, JString
from core.java.sqlite_prefs_bridge import install_sqlite_and_prefs_grundset


def _make_stubs():
    stubs = AndroidStubs()
    install_sqlite_and_prefs_grundset(stubs)
    install_g11_stubs(stubs)
    return stubs


def _R(stubs, cls, name, sig, args=(), static=False):
    ok, val = stubs.resolve(cls, name, sig, list(args), static)
    assert ok, f"Missing JCA stub: {cls}->{name}{sig}"
    return val


def test_nist_aes_gcm_nopadding_and_aead_bad_tag():
    stubs = _make_stubs()
    # NIST SP 800-38D Test Case 4 (AES-128-GCM, 96-bit IV, 128-bit tag, AAD)
    key = bytes.fromhex("feffe9928665731c6d6a8f9467308308")
    iv = bytes.fromhex("cafebabefacedbaddecaf888")
    pt = bytes.fromhex(
        "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a72"
        "1c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39"
    )
    aad = bytes.fromhex("feedfacedeadbeeffeedfacedeadbeefabaddad2")
    exp_ct = bytes.fromhex(
        "42831ec2217774244b7221b784d0d49ce3aa212f2c02a4e035c17e2329aca12e"
        "21d514b25466931c7d8f6a5aac84aa051ba30b396a0aac973d58e091"
    )
    exp_tag = bytes.fromhex("5bc94fbc3221a5db94fae95ae7121a47")

    sk = JObject("Ljavax/crypto/spec/SecretKeySpec;")
    _R(stubs, "Ljavax/crypto/spec/SecretKeySpec;", "<init>", "([BLjava/lang/String;)V",
       (sk, JArray("[B", list(key)), JString("AES")))
    gcm = JObject("Ljavax/crypto/spec/GCMParameterSpec;")
    _R(stubs, "Ljavax/crypto/spec/GCMParameterSpec;", "<init>", "(I[B)V",
       (gcm, 128, JArray("[B", list(iv))))

    c_enc = _R(stubs, "Ljavax/crypto/Cipher;", "getInstance", "(Ljava/lang/String;)Ljavax/crypto/Cipher;",
               (JString("AES/GCM/NoPadding"),), True)
    _R(stubs, "Ljavax/crypto/Cipher;", "init", "(ILjava/security/Key;Ljava/security/spec/AlgorithmParameterSpec;)V",
       (c_enc, 1, sk, gcm))
    _R(stubs, "Ljavax/crypto/Cipher;", "updateAAD", "([B)V", (c_enc, JArray("[B", list(aad))))
    enc = _R(stubs, "Ljavax/crypto/Cipher;", "doFinal", "([B)[B", (c_enc, JArray("[B", list(pt))))
    assert bytes(enc.data) == exp_ct + exp_tag
    assert bytes(enc.data) == AESGCM(key).encrypt(iv, pt, aad)

    c_dec = _R(stubs, "Ljavax/crypto/Cipher;", "getInstance", "(Ljava/lang/String;)Ljavax/crypto/Cipher;",
               (JString("AES/GCM/NoPadding"),), True)
    _R(stubs, "Ljavax/crypto/Cipher;", "init", "(ILjava/security/Key;Ljava/security/spec/AlgorithmParameterSpec;)V",
       (c_dec, 2, sk, gcm))
    _R(stubs, "Ljavax/crypto/Cipher;", "updateAAD", "([B)V", (c_dec, JArray("[B", list(aad))))
    dec = _R(stubs, "Ljavax/crypto/Cipher;", "doFinal", "([B)[B", (c_dec, enc))
    assert bytes(dec.data) == pt

    # Manipulierter Tag muss AEADBadTagException werfen
    bad = bytearray(bytes(enc.data))
    bad[-1] ^= 0x01
    _R(stubs, "Ljavax/crypto/Cipher;", "init", "(ILjava/security/Key;Ljava/security/spec/AlgorithmParameterSpec;)V",
       (c_dec, 2, sk, gcm))
    _R(stubs, "Ljavax/crypto/Cipher;", "updateAAD", "([B)V", (c_dec, JArray("[B", list(aad))))
    with pytest.raises(DalvikException, match="AEADBadTagException"):
        _R(stubs, "Ljavax/crypto/Cipher;", "doFinal", "([B)[B", (c_dec, JArray("[B", list(bad))))


def test_nist_aes_cbc_and_ecb_vectors():
    stubs = _make_stubs()
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    pt_blk = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a")
    exp_cbc_nopad = bytes.fromhex("7649abac8119b246cee98e9b12e9197d")
    exp_ecb_nopad = bytes.fromhex("3ad77bb40d7a3660a89ecaf32466ef97")

    sk = JObject("Ljavax/crypto/spec/SecretKeySpec;")
    _R(stubs, "Ljavax/crypto/spec/SecretKeySpec;", "<init>", "([BLjava/lang/String;)V",
       (sk, JArray("[B", list(key)), JString("AES")))
    ivp = JObject("Ljavax/crypto/spec/IvParameterSpec;")
    _R(stubs, "Ljavax/crypto/spec/IvParameterSpec;", "<init>", "([B)V",
       (ivp, JArray("[B", list(iv))))

    # CBC PKCS5Padding bit-exakt gegen cryptography
    c_cbc = _R(stubs, "Ljavax/crypto/Cipher;", "getInstance", "(Ljava/lang/String;)Ljavax/crypto/Cipher;",
               (JString("AES/CBC/PKCS5Padding"),), True)
    _R(stubs, "Ljavax/crypto/Cipher;", "init", "(ILjava/security/Key;Ljava/security/spec/AlgorithmParameterSpec;)V",
       (c_cbc, 1, sk, ivp))
    enc_cbc = _R(stubs, "Ljavax/crypto/Cipher;", "doFinal", "([B)[B", (c_cbc, JArray("[B", list(pt_blk))))
    padder = sym_pad.PKCS7(128).padder()
    ref_enc = PyCipher(algorithms.AES(key), modes.CBC(iv)).encryptor().update(padder.update(pt_blk) + padder.finalize())
    assert bytes(enc_cbc.data) == ref_enc
    assert bytes(enc_cbc.data[:16]) == exp_cbc_nopad

    _R(stubs, "Ljavax/crypto/Cipher;", "init", "(ILjava/security/Key;Ljava/security/spec/AlgorithmParameterSpec;)V",
       (c_cbc, 2, sk, ivp))
    dec_cbc = _R(stubs, "Ljavax/crypto/Cipher;", "doFinal", "([B)[B", (c_cbc, enc_cbc))
    assert bytes(dec_cbc.data) == pt_blk

    # ECB PKCS5Padding & Block-0 NIST SP 800-38A F.1.1
    c_ecb = _R(stubs, "Ljavax/crypto/Cipher;", "getInstance", "(Ljava/lang/String;)Ljavax/crypto/Cipher;",
               (JString("AES/ECB/PKCS5Padding"),), True)
    _R(stubs, "Ljavax/crypto/Cipher;", "init", "(ILjava/security/Key;)V", (c_ecb, 1, sk))
    enc_ecb = _R(stubs, "Ljavax/crypto/Cipher;", "doFinal", "([B)[B", (c_ecb, JArray("[B", list(pt_blk))))
    assert bytes(enc_ecb.data[:16]) == exp_ecb_nopad
    _R(stubs, "Ljavax/crypto/Cipher;", "init", "(ILjava/security/Key;)V", (c_ecb, 2, sk))
    dec_ecb = _R(stubs, "Ljavax/crypto/Cipher;", "doFinal", "([B)[B", (c_ecb, enc_ecb))
    assert bytes(dec_ecb.data) == pt_blk


def test_real_rsa_and_ecdsa_signatures():
    stubs = _make_stubs()
    msg = b"Android RE Debugger NIST Signature Vector"

    # 1. SHA256withRSA mit bekanntem Key -> deterministisch bit-exakt wie PKCS1v15+SHA256
    priv_rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_rsa = priv_rsa.public_key()
    priv_der = priv_rsa.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    pub_der = pub_rsa.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)

    kf = _R(stubs, "Ljava/security/KeyFactory;", "getInstance", "(Ljava/lang/String;)Ljava/security/KeyFactory;",
            (JString("RSA"),), True)
    p8 = JObject("Ljava/security/spec/PKCS8EncodedKeySpec;")
    _R(stubs, "Ljava/security/spec/PKCS8EncodedKeySpec;", "<init>", "([B)V", (p8, JArray("[B", list(priv_der))))
    j_priv = _R(stubs, "Ljava/security/KeyFactory;", "generatePrivate",
                "(Ljava/security/spec/KeySpec;)Ljava/security/PrivateKey;", (kf, p8))
    x5 = JObject("Ljava/security/spec/X509EncodedKeySpec;")
    _R(stubs, "Ljava/security/spec/X509EncodedKeySpec;", "<init>", "([B)V", (x5, JArray("[B", list(pub_der))))
    j_pub = _R(stubs, "Ljava/security/KeyFactory;", "generatePublic",
               "(Ljava/security/spec/KeySpec;)Ljava/security/PublicKey;", (kf, x5))

    s_rsa = _R(stubs, "Ljava/security/Signature;", "getInstance", "(Ljava/lang/String;)Ljava/security/Signature;",
               (JString("SHA256withRSA"),), True)
    _R(stubs, "Ljava/security/Signature;", "initSign", "(Ljava/security/PrivateKey;)V", (s_rsa, j_priv))
    _R(stubs, "Ljava/security/Signature;", "update", "([B)V", (s_rsa, JArray("[B", list(msg))))
    sig_rsa = _R(stubs, "Ljava/security/Signature;", "sign", "()[B", (s_rsa,))
    assert bytes(sig_rsa.data) == priv_rsa.sign(msg, asym_pad.PKCS1v15(), hashes.SHA256())

    _R(stubs, "Ljava/security/Signature;", "initVerify", "(Ljava/security/PublicKey;)V", (s_rsa, j_pub))
    _R(stubs, "Ljava/security/Signature;", "update", "([B)V", (s_rsa, JArray("[B", list(msg))))
    assert _R(stubs, "Ljava/security/Signature;", "verify", "([B)Z", (s_rsa, sig_rsa)) == 1
    _R(stubs, "Ljava/security/Signature;", "initVerify", "(Ljava/security/PublicKey;)V", (s_rsa, j_pub))
    _R(stubs, "Ljava/security/Signature;", "update", "([B)V", (s_rsa, JArray("[B", list(msg + b"!"))))
    assert _R(stubs, "Ljava/security/Signature;", "verify", "([B)Z", (s_rsa, sig_rsa)) == 0

    # 2. SHA256withECDSA ueber KeyPairGenerator -> echte ECDSA Signatur, verifizierbar durch cryptography
    kpg = _R(stubs, "Ljava/security/KeyPairGenerator;", "getInstance", "(Ljava/lang/String;)Ljava/security/KeyPairGenerator;",
             (JString("EC"),), True)
    _R(stubs, "Ljava/security/KeyPairGenerator;", "initialize", "(I)V", (kpg, 256))
    kp = _R(stubs, "Ljava/security/KeyPairGenerator;", "generateKeyPair", "()Ljava/security/KeyPair;", (kpg,))
    ec_priv = _R(stubs, "Ljava/security/KeyPair;", "getPrivate", "()Ljava/security/PrivateKey;", (kp,))
    ec_pub = _R(stubs, "Ljava/security/KeyPair;", "getPublic", "()Ljava/security/PublicKey;", (kp,))
    ec_pub_der = bytes(_R(stubs, "Ljava/security/PublicKey;", "getEncoded", "()[B", (ec_pub,)).data)

    s_ec = _R(stubs, "Ljava/security/Signature;", "getInstance", "(Ljava/lang/String;)Ljava/security/Signature;",
              (JString("SHA256withECDSA"),), True)
    _R(stubs, "Ljava/security/Signature;", "initSign", "(Ljava/security/PrivateKey;)V", (s_ec, ec_priv))
    _R(stubs, "Ljava/security/Signature;", "update", "([B)V", (s_ec, JArray("[B", list(msg))))
    sig_ec = _R(stubs, "Ljava/security/Signature;", "sign", "()[B", (s_ec,))

    ref_pub = serialization.load_der_public_key(ec_pub_der)
    ref_pub.verify(bytes(sig_ec.data), msg, ec.ECDSA(hashes.SHA256()))

    _R(stubs, "Ljava/security/Signature;", "initVerify", "(Ljava/security/PublicKey;)V", (s_ec, ec_pub))
    _R(stubs, "Ljava/security/Signature;", "update", "([B)V", (s_ec, JArray("[B", list(msg))))
    assert _R(stubs, "Ljava/security/Signature;", "verify", "([B)Z", (s_ec, sig_ec)) == 1
