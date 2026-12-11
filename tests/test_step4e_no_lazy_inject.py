# -*- coding: utf-8 -*-
"""Pflichttest Schritt 4e: _maybe_lazy_inject (@Inject-Erfindung) ist abgeklemmt."""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core.java import smali as Sm
from core.java.dalvik import DalvikVM


def test_uninitialized_inject_field_returns_null_without_di_fabrication():
    smali_repo = """.class public Lcom/example/Repo;
.super Ljava/lang/Object;
.method public constructor <init>()V
    .registers 1
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method
"""
    smali_pres = """.class public Lcom/example/Presenter;
.super Ljava/lang/Object;
.field public repo:Lcom/example/Repo;
    .annotation runtime Ljavax/inject/Inject;
    .end annotation
.end field

.method public constructor <init>()V
    .registers 1
    invoke-direct {p0}, Ljava/lang/Object;-><init>()V
    return-void
.end method

.method public getRepo()Lcom/example/Repo;
    .registers 2
    iget-object v0, p0, Lcom/example/Presenter;->repo:Lcom/example/Repo;
    return-object v0
.end method
"""

    class _Prov:
        _srcs = {
            "Lcom/example/Repo;": smali_repo,
            "Lcom/example/Presenter;": smali_pres,
        }

        def has_class(self, d):
            return d in self._srcs

        def get_source(self, d):
            return self._srcs.get(d)

        def get_super(self, d):
            return "Ljava/lang/Object;" if d in self._srcs else None

    vm = DalvikVM()
    vm.class_provider = _Prov()
    for s in _Prov._srcs.values():
        for md in Sm.parse_class(s)[1]:
            vm.register(md)

    from core.java.objects import JObject
    p = JObject("Lcom/example/Presenter;")
    vm.invoke("Lcom/example/Presenter;", "<init>", "()V", (p,))
    got = vm.invoke("Lcom/example/Presenter;", "getRepo", "()Lcom/example/Repo;", (p,))
    assert got is None
    assert len(vm._di_singletons) == 0
    assert "repo" not in p.fields
