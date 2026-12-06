"""FAREHUNT entry point."""
import sys


def selftest() -> int:
    """Used by CI on the built exe: import everything and run the engine on fake data."""
    import os
    import tempfile

    os.environ["APPDATA"] = tempfile.mkdtemp()
    import customtkinter  # noqa: F401
    import pystray  # noqa: F401
    import selenium  # noqa: F401
    import winotify  # noqa: F401
    from farehunt import gui  # noqa: F401
    from farehunt.config import Settings
    from farehunt.db import DB
    from farehunt.detector import evaluate

    s = Settings()
    assert len(s.watches()) == 2
    DB(os.path.join(os.environ["APPDATA"], "t.db"))
    assert evaluate(100, [], None, 15, 30, target=200).tier == "mega"
    print("SELFTEST OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    from farehunt.gui import main

    main()
