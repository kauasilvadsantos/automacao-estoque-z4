"""Janelas de confirmação: mostram o que vai ser enviado antes de enviar."""

from __future__ import annotations

import tkinter as tk
from tkinter import scrolledtext, ttk

from .tema import fonte_mono


def _confirmar(root, C, json_mod, titulo, linhas, url, corpo) -> bool:
    win = tk.Toplevel(root)
    win.title(titulo)
    win.geometry("580x460")
    win.configure(bg=C["BG"])
    win.transient(root)
    win.grab_set()

    ttk.Label(win, text=titulo, style="Title.TLabel").pack(anchor="w", padx=16, pady=(14, 8))
    for ln in linhas:
        ttk.Label(win, text=ln).pack(anchor="w", padx=16, pady=2)
    ttk.Label(win, text=f"Requisição: {url}", style="Muted.TLabel").pack(anchor="w", padx=16, pady=(10, 0))
    ttk.Label(win, text="Corpo (JSON) que será enviado:", style="Muted.TLabel").pack(anchor="w", padx=16)
    t = scrolledtext.ScrolledText(win, height=9, font=(fonte_mono(), 9),
                                  bg=C["CARD"], fg=C["TEXT"], insertbackground=C["TEXT"],
                                  borderwidth=1, relief="solid")
    t.pack(fill="both", expand=True, padx=16, pady=6)
    t.insert("1.0", json_mod.dumps(corpo, indent=2, ensure_ascii=False))
    t.config(state="disabled")

    resultado = {"ok": False}
    rod = ttk.Frame(win)
    rod.pack(fill="x", pady=(4, 12))
    ttk.Button(rod, text="Confirmar e enviar", style="Accent.TButton",
               command=lambda: (resultado.__setitem__("ok", True), win.destroy())).pack(side="right", padx=16)
    ttk.Button(rod, text="Cancelar", command=win.destroy).pack(side="right")
    win.wait_window()
    return resultado["ok"]


def _confirmar_lote(root, C, validos, invalidos) -> bool:
    win = tk.Toplevel(root)
    win.title("Confirmar troca de localização em lote")
    win.geometry("560x520")
    win.configure(bg=C["BG"])
    win.transient(root)
    win.grab_set()

    ttk.Label(win, text=f"Trocar a localização de {len(validos)} item(ns)",
              style="Title.TLabel").pack(anchor="w", padx=16, pady=(14, 4))
    if invalidos:
        ttk.Label(win, text=f"{len(invalidos)} linha(s) com problema serão ignoradas.",
                  style="Muted.TLabel").pack(anchor="w", padx=16)
    ttk.Label(win, text="Revise antes de processar:", style="Muted.TLabel").pack(
        anchor="w", padx=16, pady=(8, 0))

    t = scrolledtext.ScrolledText(win, height=15, font=(fonte_mono(), 9),
                                  bg=C["CARD"], fg=C["TEXT"], insertbackground=C["TEXT"],
                                  borderwidth=1, relief="solid")
    t.pack(fill="both", expand=True, padx=16, pady=6)
    linhas = [f"{s}   →   {v}" for s, v in validos]
    if invalidos:
        linhas += [""] + [f"IGNORADO: {s}  ({e})" for s, e in invalidos]
    t.insert("1.0", "\n".join(linhas))
    t.config(state="disabled")

    resultado = {"ok": False}
    rod = ttk.Frame(win)
    rod.pack(fill="x", pady=(4, 12))
    ttk.Button(rod, text="Confirmar e trocar", style="Accent.TButton",
               command=lambda: (resultado.__setitem__("ok", True), win.destroy())).pack(side="right", padx=16)
    ttk.Button(rod, text="Cancelar", command=win.destroy).pack(side="right")
    win.wait_window()
    return resultado["ok"]
