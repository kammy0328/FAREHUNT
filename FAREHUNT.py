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
    try:                               # report which typeface Tk really uses (bundled Pretendard JP expected)
        import tkinter as tk
        import tkinter.font as tkfont
        from farehunt import fonts
        root = tk.Tk()
        root.withdraw()
        got = [tkfont.Font(root=root, family=f).actual("family") for f in (fonts.REG, fonts.SEMI)]
        line = f"FONT loaded: {fonts.STATE['ok']} -> {got}"
        print(line)
        with open(os.path.join(tempfile.gettempdir(), "farehunt_selftest.txt"), "w", encoding="utf-8") as f:
            f.write(line)
        root.destroy()
    except tk.TclError as e:
        print("FONT check skipped:", e)
    print("SELFTEST OK")
    return 0


def naver_test(out_path) -> int:
    """Used by CI: run a real Naver search through the bundled Selenium + Edge and report."""
    import datetime as dt
    import json
    import time

    from farehunt.sources import naver
    d = (dt.date.today() + dt.timedelta(days=45)).isoformat()
    r = (dt.date.today() + dt.timedelta(days=49)).isoformat()
    t = time.time()
    try:
        offers = naver.search("SEL", "OSA", d, r)
        res = {"ok": True, "count": len(offers), "seconds": round(time.time() - t),
               "cheapest": min((o.price for o in offers), default=None)}
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "error": f"{type(e).__name__}: {e}", "seconds": round(time.time() - t)}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    return 0 if res["ok"] and res.get("count") else 1


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    if "--naver-test" in sys.argv:
        sys.exit(naver_test(sys.argv[sys.argv.index("--naver-test") + 1]))
    from farehunt.gui import main

    main()
