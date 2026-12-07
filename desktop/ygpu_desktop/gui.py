"""Fenêtre de l'application desktop (tkinter, fourni avec Python)."""
import queue
import time
import tkinter as tk
from dataclasses import replace
from tkinter import messagebox, ttk

from . import __version__, config, gpu
from .agent import Agent

BLUE = "#0164d9"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Y-GPU Desktop {__version__}")
        self.minsize(600, 680)
        self.cfg = config.load()
        self.agent = None
        self.events = queue.Queue()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._quit)
        self.after(300, self._pump)
        if not config.validate(self.cfg):
            self.after(500, self._start)

    # ------------------------------------------------------------------ interface
    def _build(self):
        pad = {"padx": 10, "pady": 4}
        head = tk.Frame(self, bg=BLUE)
        head.pack(fill="x")
        tk.Label(head, text="Y-GPU Desktop", fg="white", bg=BLUE, font=("Segoe UI", 14, "bold")).pack(side="left", **pad)
        hw = gpu.detect()
        tk.Label(head, text=hw["gpu_model"] or "Aucun GPU NVIDIA détecté", fg="white", bg=BLUE).pack(side="right", **pad)

        form = ttk.LabelFrame(self, text="Connexion")
        form.pack(fill="x", padx=10, pady=8)
        self.vars = {}
        self._fields(form, (("server_url", "Adresse de Y-GPU", False), ("token", "Jeton de l'ordinateur", True)))

        eng = ttk.LabelFrame(self, text="Moteur d'inférence : RustingStrata")
        eng.pack(fill="x", padx=10, pady=(0, 8))
        self.managed = tk.BooleanVar(value=self.cfg.strata_managed)
        ttk.Checkbutton(eng, text="Lancer RustingStrata avec l'application (GPU de cet ordinateur)",
                        variable=self.managed).grid(row=0, column=0, columnspan=3, sticky="w", **pad)
        self._fields(eng, (("strata_bin", "Binaire rustingstrata (vide = PATH)", False, "file"),
                           ("model_path", "Modèle .gguf", False, "file"),
                           ("mmproj_path", "Projecteur images (mmproj)", False, "file"),
                           ("strata_port", "Port local", False),
                           ("engine_url", "ou instance déjà lancée (URL)", False),
                           ("engine_api_key", "Clé de cette instance", True)), start=1)

        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=10)
        self.btn = ttk.Button(bar, text="Démarrer", command=self._toggle)
        self.btn.pack(side="left")
        ttk.Button(bar, text="Enregistrer", command=self._save).pack(side="left", padx=6)
        ttk.Button(bar, text="Tester RustingStrata", command=self._test).pack(side="left")

        stat = ttk.Frame(self)
        stat.pack(fill="x", padx=10, pady=8)
        self.state = tk.StringVar(value="État : arrêté")
        self.count = tk.StringVar(value="Tâches : 0 traitées · 0 échecs")
        ttk.Label(stat, textvariable=self.state, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(stat, textvariable=self.count).pack(anchor="w")

        logf = ttk.LabelFrame(self, text="Journal")
        logf.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log = tk.Text(logf, height=12, state="disabled", wrap="word")
        self.log.pack(fill="both", expand=True)

    def _fields(self, frame, rows, start=0):
        pad = {"padx": 10, "pady": 3}
        for i, row in enumerate(rows, start):
            key, label, secret = row[:3]
            ttk.Label(frame, text=label).grid(row=i, column=0, sticky="w", **pad)
            v = tk.StringVar(value=str(getattr(self.cfg, key)))
            ttk.Entry(frame, textvariable=v, show="•" if secret else "", width=44).grid(row=i, column=1, sticky="ew", **pad)
            if len(row) > 3:
                ttk.Button(frame, text="…", width=3, command=lambda v=v: self._browse(v)).grid(row=i, column=2, **pad)
            self.vars[key] = v
        frame.columnconfigure(1, weight=1)

    def _browse(self, var):
        from tkinter import filedialog
        path = filedialog.askopenfilename()
        if path:
            var.set(path)

    def _form(self):
        values = {k: v.get().strip() for k, v in self.vars.items()}
        try:
            values["strata_port"] = int(values["strata_port"])
        except ValueError:
            pass
        return replace(self.cfg, strata_managed=self.managed.get(), **values)

    def _write(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S ") + text + "\n")
        self.log.see("end")
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 500:
            self.log.delete("1.0", f"{lines - 500}.0")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------------ actions
    def _save(self):
        cfg = self._form()
        errors = config.validate(cfg)
        if errors:
            messagebox.showerror("Configuration", "\n".join(errors))
            return False
        self.cfg = cfg
        config.save(cfg)
        self._write("Configuration enregistrée.")
        return True

    def _start(self):
        if not self._save():
            return
        self.agent = Agent(self.cfg, on_event=lambda kind, text: self.events.put((kind, text)))
        self.agent.start()
        self.btn.configure(text="Arrêter")

    def _toggle(self):
        if self.agent and self.agent.thread and self.agent.thread.is_alive():
            self.agent.stop()
            self.btn.configure(text="Démarrer")
            self._write("Arrêt demandé (la tâche en cours se termine).")
        else:
            self._start()

    def _test(self):
        if self.agent and self.agent.thread and self.agent.thread.is_alive():
            messagebox.showinfo("RustingStrata", "L'application tourne déjà : voir le journal.")
            return
        cfg = self._form()
        self._write("Test de RustingStrata (le chargement du modèle peut prendre une minute)…")

        def run():
            probe = Agent(cfg, on_event=lambda kind, text: self.events.put((kind, text)))
            try:
                self.events.put(("ok", f"RustingStrata répond : {probe.test_engine()[:200] or '(réponse vide)'}"))
            except Exception as exc:  # affiché dans le journal
                self.events.put(("error", f"Test échoué : {exc}"))
            finally:
                probe.stop_engine()
        import threading
        threading.Thread(target=run, daemon=True).start()

    def _pump(self):
        while not self.events.empty():
            kind, text = self.events.get_nowait()
            if kind == "state":
                self.state.set(f"État : {text}")
                if text in ("arrêté", "jeton refusé"):
                    self.btn.configure(text="Démarrer")
            else:
                self._write(text)
        if self.agent:
            self.count.set(f"Tâches : {self.agent.done} traitées · {self.agent.failed} échecs")
        self.after(500, self._pump)

    def _quit(self):
        if self.agent:
            self.agent.stop()
            self.agent.stop_engine()  # jamais de RustingStrata orphelin qui garderait la VRAM
        self.destroy()


def main():
    App().mainloop()
