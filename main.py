import config as cfg
from repl import run


def main() -> None:
    """B — architectural intelligence beneath the surface."""
    conf = cfg.load()
    run(conf)
