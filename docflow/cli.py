"""Command line.

docflow process invoices/*.pdf scans/*.jpg            # batch-process files
docflow process inbox/ --extractor baseline --json    # whole folder, rules only
docflow serve                                         # API + review UI
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .config import Settings, get_settings
from .container import build_container
from .ingest import SUPPORTED


def _files(paths: list[str]) -> list[Path]:
    out = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.suffix.lower() in SUPPORTED)
        elif p.suffix.lower() in SUPPORTED:
            out.append(p)
    return out


def cmd_process(args) -> int:
    overrides = {}
    if args.extractor:
        overrides["extractor"] = args.extractor
    if args.memory:
        overrides["database_url"] = "sqlite://"
    settings = Settings(**overrides) if overrides else get_settings()
    pipeline = build_container(settings).pipeline

    files = _files(args.paths)
    if not files:
        print("No PDF or image files found.", file=sys.stderr)
        return 2
    results = []
    for path in files:
        doc, created = pipeline.submit(path.name, path.read_bytes())
        if created or args.reprocess:
            doc = pipeline.process(doc.id)
        data = doc.data
        results.append({"id": doc.id, "file": path.name, "status": doc.status,
                        "issues": [i["message"] for i in doc.issues],
                        "data": data.model_dump() if data else None})  # fmt: skip
        if not args.json:
            total = (
                f"{data.currency or ''} {data.total:,.2f}"
                if data and data.total is not None
                else ""
            )
            supplier = (data.supplier_name or "")[:28] if data else ""
            print(f"{doc.id:>4}  {path.name[:28]:<28}  {doc.status:<14} {supplier:<28} {total:>14}")
            for msg in results[-1]["issues"]:
                print(f"      - {msg}")
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


def cmd_serve(args) -> int:
    import uvicorn

    uvicorn.run("docflow.web.app:create_app", factory=True, host=args.host, port=args.port,
                reload=args.reload)  # fmt: skip
    return 0


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    parser = argparse.ArgumentParser(prog="docflow", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("process", help="extract and validate files")
    p.add_argument("paths", nargs="+")
    p.add_argument("--extractor", choices=["openai", "baseline"])
    p.add_argument("--json", action="store_true", help="print results as JSON")
    p.add_argument("--memory", action="store_true", help="don't persist to the database")
    p.add_argument("--reprocess", action="store_true", help="re-run already processed files")
    p.set_defaults(fn=cmd_process)

    s = sub.add_parser("serve", help="run the API and review UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--reload", action="store_true")
    s.set_defaults(fn=cmd_serve)

    args = parser.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
