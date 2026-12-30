"""Small cross-platform desktop window (tkinter ships with Python on Windows/macOS; Linux: python3-tk)."""
from . import db, permissions


def run():
    import tkinter as tk
    from tkinter import messagebox, scrolledtext

    conn = db.connect()
    root = tk.Tk()
    root.title("ctxvault")
    root.geometry("760x560")

    top = tk.Frame(root); top.pack(fill="x", padx=8, pady=6)
    q = tk.Entry(top); q.pack(side="left", fill="x", expand=True)
    out = scrolledtext.ScrolledText(root, wrap="word"); out.pack(fill="both", expand=True, padx=8)

    def show(text):
        out.delete("1.0", "end"); out.insert("end", text)

    def do_search(*_):
        show(db.format_recall(db.search_memories(conn, q.get(), 20)) if q.get().strip()
             else db.format_recall(db.list_recent(conn, 30)))

    def do_save():
        win = tk.Toplevel(root); win.title("Save memory")
        t = tk.Entry(win, width=60); t.pack(padx=8, pady=4)
        b = tk.Text(win, width=60, height=8); b.pack(padx=8, pady=4)

        def ok():
            try:
                db.save_memory(conn, t.get(), b.get("1.0", "end").strip(), client="gui")
                win.destroy(); do_search()
            except (db.SecretDetected, ValueError) as e:
                messagebox.showerror("Not saved", str(e))
        tk.Button(win, text="Save", command=ok).pack(pady=6)

    def do_grants():
        g = permissions.list_grants()
        show("\n".join(f"{x['kind']}\t{x['path']}" for x in g) or "No permissions granted.")

    for label, fn in (("Search / Recent", do_search), ("Save…", do_save), ("Permissions", do_grants)):
        tk.Button(top, text=label, command=fn).pack(side="left", padx=3)
    q.bind("<Return>", do_search)
    do_search()
    root.mainloop()
