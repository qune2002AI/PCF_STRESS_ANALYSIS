"""PDF ISO -> PCF converter, standalone entry point.

With arguments it is the command-line tool (same options as
``python -m stress.iso2pcf``); without arguments it opens a small window.
"""
import contextlib
import io
import os
import sys
import threading

from stress import iso2pcf


def gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("ISO PDF → PCF 변환기")
    root.geometry("760x520")

    pdf_var = tk.StringVar()
    out_var = tk.StringVar()
    ref_var = tk.StringVar()
    gap_var = tk.StringVar(value="3")
    vtype_var = tk.StringVar(value="GATE")
    vclass_var = tk.StringVar(value="150")
    anch_var = tk.StringVar(value="start")

    def pick_pdf():
        f = filedialog.askopenfilename(filetypes=[("PDF", "*.pdf")])
        if f:
            pdf_var.set(f)
            out_var.set(os.path.splitext(f)[0] + ".pcf")

    def pick_out():
        f = filedialog.asksaveasfilename(defaultextension=".pcf", filetypes=[("PCF", "*.pcf")])
        if f:
            out_var.set(f)

    def pick_ref():
        f = filedialog.askopenfilename(filetypes=[("PCF", "*.pcf")])
        if f:
            ref_var.set(f)

    frm = ttk.Frame(root, padding=8)
    frm.pack(fill="both", expand=True)
    rows = [("ISO 도면 PDF", pdf_var, pick_pdf), ("출력 PCF", out_var, pick_out),
            ("비교용 PCF (선택)", ref_var, pick_ref)]
    for r, (lab, var, cmd) in enumerate(rows):
        ttk.Label(frm, text=lab).grid(row=r, column=0, sticky="w")
        ttk.Entry(frm, textvariable=var, width=70).grid(row=r, column=1, sticky="we", padx=4)
        ttk.Button(frm, text="찾기…", command=cmd).grid(row=r, column=2)
    opt = ttk.Frame(frm)
    opt.grid(row=3, column=0, columnspan=3, sticky="w", pady=6)
    ttk.Label(opt, text="가이드 GAP(mm)").pack(side="left")
    ttk.Entry(opt, textvariable=gap_var, width=5).pack(side="left", padx=(2, 10))
    ttk.Label(opt, text="밸브 종류").pack(side="left")
    ttk.Combobox(opt, textvariable=vtype_var, width=10, state="readonly",
                 values=["GATE", "GLOBE", "CHECK", "BALL", "BUTTERFLY"]).pack(side="left", padx=(2, 10))
    ttk.Label(opt, text="Class").pack(side="left")
    ttk.Combobox(opt, textvariable=vclass_var, width=6, state="readonly",
                 values=["150", "300", "600"]).pack(side="left", padx=(2, 10))
    ttk.Label(opt, text="앵커").pack(side="left")
    ttk.Combobox(opt, textvariable=anch_var, width=7, state="readonly",
                 values=["start", "both", "end", "none"]).pack(side="left", padx=2)
    log = tk.Text(frm, height=20, wrap="none", font=("Consolas", 9))
    log.grid(row=5, column=0, columnspan=3, sticky="nsew")
    frm.columnconfigure(1, weight=1)
    frm.rowconfigure(5, weight=1)

    def run():
        if not pdf_var.get():
            messagebox.showwarning("변환", "PDF 파일을 선택하세요.")
            return
        args = [pdf_var.get(), "--gap", gap_var.get() or "0", "--valve-type", vtype_var.get(),
                "--valve-class", vclass_var.get(), "--anchors", anch_var.get()]
        if out_var.get():
            args += ["-o", out_var.get()]
        if ref_var.get():
            args += ["--ref", ref_var.get()]
        btn.config(state="disabled")
        log.delete("1.0", "end")
        log.insert("end", "변환 중…\n")

        def work():
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                    iso2pcf.main(args)
                msg = buf.getvalue() + "\n완료.\n"
            except SystemExit:
                msg = buf.getvalue()
            except Exception as e:                      # show, don't crash the window
                msg = buf.getvalue() + f"\n오류: {e!r}\n"
            root.after(0, lambda: (log.delete("1.0", "end"), log.insert("end", msg),
                                   btn.config(state="normal")))
        threading.Thread(target=work, daemon=True).start()

    btn = ttk.Button(frm, text="PCF로 변환", command=run)
    btn.grid(row=4, column=0, columnspan=3, pady=4)
    root.mainloop()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        iso2pcf.main(sys.argv[1:])
        sys.exit(0)
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import ctypes                    # double-clicked: hide the console
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd and ctypes.windll.kernel32.GetConsoleProcessList((ctypes.c_uint * 2)(), 2) <= 1:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    gui()
