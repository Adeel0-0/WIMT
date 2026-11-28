"""python -m tle.api --host 127.0.0.1 --port 8000 [--engine fake|lake|live|live+lake]"""
from __future__ import annotations

import argparse
import logging
import os


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m tle.api", description="Rail ETA API server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--engine", choices=["fake", "lake", "live", "live+lake"], default=None,
                    help="serving engine (default: $TLE_ENGINE or fake); live+lake = live at / "
                         "and the dataset replay at /replay/")
    ap.add_argument("--lake", default=None, help="lake directory for --engine lake (default data/lake)")
    args = ap.parse_args(argv)
    if args.engine:
        os.environ["TLE_ENGINE"] = args.engine
    if args.lake:
        os.environ["TLE_LAKE"] = args.lake
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    import uvicorn

    from tle.api.app import create_app
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
