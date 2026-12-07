"""Détection du GPU de l'ordinateur (informatif : Y-GPU l'affiche dans son tableau de bord)."""
import shutil
import subprocess


def detect():
    """{gpu_model, vram_mb} ou valeurs vides si aucun GPU NVIDIA n'est visible."""
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            out = subprocess.run([exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10, check=False).stdout
            rows = [r.split(",") for r in out.strip().splitlines() if "," in r]
            if rows:
                names = sorted({r[0].strip() for r in rows})
                vram = sum(int(float(r[1])) for r in rows if r[1].strip().replace(".", "", 1).isdigit())
                label = " + ".join(names) if len(rows) == 1 else f"{len(rows)} × " + " + ".join(names)
                return {"gpu_model": label[:80], "vram_mb": vram}
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return {"gpu_model": "", "vram_mb": 0}
