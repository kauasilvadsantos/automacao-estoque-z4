"""Automação de Estoque. Uso: python estoque_z4.py

Lê do Tiny sozinho a cada 5 minutos e só escreve depois de uma confirmação que
mostra o que vai ser enviado.
"""

import os

from estoque.ajustes import base_dir


def main():
    from estoque.tela import main as abrir
    abrir()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        msg = traceback.format_exc()
        try:
            with open(os.path.join(base_dir(), "erro_estoque_z4.txt"), "w", encoding="utf-8") as f:
                f.write(msg)
        except Exception:
            pass
        try:
            import tkinter as tk
            from tkinter import scrolledtext
            r = tk.Tk()
            r.title("Erro ao iniciar o Estoque Z4")
            r.geometry("700x440")
            t = scrolledtext.ScrolledText(r, wrap="word", font=("Consolas", 9))
            t.pack(fill="both", expand=True, padx=8, pady=8)
            t.insert("1.0", msg)
            r.mainloop()
        except Exception:
            print(msg)
