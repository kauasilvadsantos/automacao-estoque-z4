"""Cores claras e escuras, fontes e estilo dos componentes."""

from __future__ import annotations


PALETA_CLARA = {
    "BG": "#f1f4f9", "CARD": "#ffffff", "PRIMARY": "#2563eb", "PRIMARY_D": "#1d4ed8",
    "TEXT": "#0f172a", "MUTED": "#64748b", "BORDER": "#dbe2ea", "SUCCESS": "#059669",
    "DANGER": "#dc2626", "ROW_ALT": "#f6f8fc", "ZERO": "#fde8e8", "HEAD": "#e6ebf2",
    "BTN": "#e2e8f0", "BTN_ACTIVE": "#cbd5e1", "TAB_BG": "#e6ebf2", "HEAD_ACTIVE": "#d3dbe6",
    "ACCENT_FG": "#ffffff", "ACCENT_DIS_BG": "#9db4f0", "ACCENT_DIS_FG": "#eef1f5",
    "SEL_FG": "#ffffff", "TREE_OK": "#d9f5e5", "STATUS_BG": "#e6ebf2",
}

PALETA_ESCURA = {
    "BG": "#171a21", "CARD": "#21242d", "PRIMARY": "#3b82f6", "PRIMARY_D": "#2563eb",
    "TEXT": "#e6e8eb", "MUTED": "#9aa1ac", "BORDER": "#343947", "SUCCESS": "#34d399",
    "DANGER": "#f87171", "ROW_ALT": "#262a34", "ZERO": "#4a2326", "HEAD": "#2a2e39",
    "BTN": "#33363f", "BTN_ACTIVE": "#3f424c", "TAB_BG": "#1c1f27", "HEAD_ACTIVE": "#3a3d46",
    "ACCENT_FG": "#ffffff", "ACCENT_DIS_BG": "#37425e", "ACCENT_DIS_FG": "#9aa1ac",
    "SEL_FG": "#ffffff", "TREE_OK": "#1f3a2a", "STATUS_BG": "#1c1f27",
}


def paleta_do_modo(modo: str) -> dict:
    return dict(PALETA_ESCURA if str(modo).lower() == "escuro" else PALETA_CLARA)


# fonte com fallback: Segoe UI no Windows; em outros sistemas usa a melhor disponível
_FONTE_UI = None
_FONTE_MONO = None


def fonte_ui(root=None) -> str:
    global _FONTE_UI
    if _FONTE_UI is None:
        import tkinter.font as tkfont
        fams = set(tkfont.families(root))
        _FONTE_UI = next((f for f in ("Segoe UI", "Noto Sans", "DejaVu Sans")
                          if f in fams), "TkDefaultFont")
    return _FONTE_UI


def fonte_mono(root=None) -> str:
    global _FONTE_MONO
    if _FONTE_MONO is None:
        import tkinter.font as tkfont
        fams = set(tkfont.families(root))
        _FONTE_MONO = next((f for f in ("Consolas", "Cascadia Mono", "DejaVu Sans Mono",
                                        "Courier New") if f in fams), "TkFixedFont")
    return _FONTE_MONO


def configurar_estilo(root, C: dict):
    """Aplica (ou re-aplica) os estilos ttk usando a paleta C."""
    from tkinter import ttk
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except Exception:
        pass
    root.configure(bg=C["BG"])
    fam = fonte_ui(root)
    base = (fam, 10)
    st.configure(".", background=C["BG"], foreground=C["TEXT"], font=base)
    st.configure("TFrame", background=C["BG"])
    st.configure("Card.TFrame", background=C["CARD"])
    st.configure("TLabel", background=C["BG"], foreground=C["TEXT"], font=base)
    st.configure("Muted.TLabel", background=C["BG"], foreground=C["MUTED"])
    st.configure("Title.TLabel", background=C["BG"], foreground=C["TEXT"], font=(fam, 11, "bold"))
    st.configure("OK.TLabel", background=C["BG"], foreground=C["SUCCESS"], font=(fam, 10, "bold"))
    st.configure("TLabelframe", background=C["BG"], bordercolor=C["BORDER"],
                 relief="solid", borderwidth=1)
    st.configure("TLabelframe.Label", background=C["BG"], foreground=C["MUTED"],
                 font=(fam, 10, "bold"))
    st.configure("TEntry", fieldbackground=C["CARD"], foreground=C["TEXT"],
                 insertcolor=C["TEXT"], bordercolor=C["BORDER"], padding=5,
                 lightcolor=C["BORDER"], darkcolor=C["BORDER"])
    # campo desabilitado (ex.: preço já cadastrado) com cor coerente nos 2 temas
    st.map("TEntry", fieldbackground=[("disabled", C["BTN"])],
           foreground=[("disabled", C["MUTED"])])
    st.configure("TCombobox", fieldbackground=C["CARD"], foreground=C["TEXT"], padding=5,
                 arrowcolor=C["TEXT"], bordercolor=C["BORDER"],
                 lightcolor=C["BORDER"], darkcolor=C["BORDER"])
    # combobox "readonly" (a usada nos depósitos) com as cores certas nos 2 temas
    st.map("TCombobox",
           fieldbackground=[("readonly", C["CARD"]), ("disabled", C["BTN"])],
           foreground=[("readonly", C["TEXT"]), ("disabled", C["MUTED"])])
    st.configure("TRadiobutton", background=C["BG"], foreground=C["TEXT"], font=base)
    st.map("TRadiobutton", background=[("active", C["BG"])])
    # botões
    st.configure("TButton", background=C["BTN"], foreground=C["TEXT"], font=base,
                 padding=(13, 8), borderwidth=0, focuscolor=C["BG"])
    st.map("TButton", background=[("active", C["BTN_ACTIVE"])])
    st.configure("Accent.TButton", background=C["PRIMARY"], foreground=C["ACCENT_FG"],
                 padding=(15, 9), font=(fam, 10, "bold"))
    st.map("Accent.TButton",
           background=[("active", C["PRIMARY_D"]), ("disabled", C["ACCENT_DIS_BG"])],
           foreground=[("disabled", C["ACCENT_DIS_FG"])])
    # botão de ação destrutiva (Limpar/Descartar): texto vermelho, discreto
    st.configure("Danger.TButton", background=C["BTN"], foreground=C["DANGER"],
                 padding=(13, 8), borderwidth=0, focuscolor=C["BG"])
    st.map("Danger.TButton", background=[("active", C["BTN_ACTIVE"])])
    # notebook
    st.configure("TNotebook", background=C["BG"], borderwidth=0, tabmargins=(8, 8, 8, 0),
                 bordercolor=C["BORDER"], lightcolor=C["BG"], darkcolor=C["BG"])
    st.configure("TNotebook.Tab", background=C["TAB_BG"], foreground=C["MUTED"],
                 padding=(8, 9), font=(fam, 10, "bold"), borderwidth=0)
    st.map("TNotebook.Tab", background=[("selected", C["CARD"])],
           foreground=[("selected", C["PRIMARY"])],
           lightcolor=[("selected", C["CARD"])], darkcolor=[("selected", C["CARD"])])
    # treeview
    st.configure("Treeview", background=C["CARD"], fieldbackground=C["CARD"],
                 foreground=C["TEXT"], rowheight=32, font=base, borderwidth=0,
                 lightcolor=C["BORDER"], darkcolor=C["BORDER"], bordercolor=C["BORDER"])
    st.configure("Treeview.Heading", background=C["HEAD"], foreground=C["TEXT"],
                 font=(fam, 10, "bold"), padding=8, relief="flat")
    st.map("Treeview.Heading", background=[("active", C["HEAD_ACTIVE"])])
    st.map("Treeview", background=[("selected", C["PRIMARY"])],
           foreground=[("selected", C["SEL_FG"])])
    # popup interno da combobox (Listbox) segue o tema
    # barras de rolagem acompanham o tema (o clam usa o estilo base TScrollbar)
    st.configure("TScrollbar", background=C["BTN"], troughcolor=C["BG"],
                 bordercolor=C["BG"], arrowcolor=C["MUTED"],
                 lightcolor=C["BTN"], darkcolor=C["BTN"], relief="flat")
    st.map("TScrollbar",
           background=[("active", C["BTN_ACTIVE"]), ("pressed", C["BTN_ACTIVE"])])
    root.option_add("*TCombobox*Listbox.background", C["CARD"])
    root.option_add("*TCombobox*Listbox.foreground", C["TEXT"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["PRIMARY"])
    root.option_add("*TCombobox*Listbox.selectForeground", C["SEL_FG"])
    return st
