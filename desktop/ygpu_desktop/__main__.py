"""ygpu-desktop            → fenêtre
ygpu-desktop --headless → service sans fenêtre (configuration déjà enregistrée), pour un démarrage automatique."""
import argparse
import logging
import signal
import sys

from . import __version__, config
from .agent import Agent


def headless():
    cfg = config.load()
    errors = config.validate(cfg)
    if errors:
        print("Configuration incomplète :\n- " + "\n- ".join(errors) +
              f"\nOuvrez l'application une fois pour la renseigner ({config.config_dir()}).", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    agent = Agent(cfg, on_event=lambda kind, text: logging.info("[%s] %s", kind, text))
    signal.signal(signal.SIGTERM, lambda *_: agent.stop())
    try:
        agent.run()
    except KeyboardInterrupt:
        agent.stop()
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="ygpu-desktop", description="Ordinateur interne au service de Y-GPU")
    p.add_argument("--headless", action="store_true", help="service sans fenêtre")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    if args.headless:
        return headless()
    from .gui import main as gui
    gui()
    return 0


if __name__ == "__main__":
    sys.exit(main())
