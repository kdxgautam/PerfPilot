"""Export recorded evidence or serve the local read-only dashboard API."""

import argparse
from pathlib import Path

import uvicorn

from perfpilot.api import export_bundle, export_demonstration


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("export", "add-demonstration", "serve"))
    parser.add_argument("--bundle", type=Path, default=Path("artifacts/m11-demo"))
    parser.add_argument("--workflow", type=Path, help="demonstration workflow result.json")
    parser.add_argument("--outcome", type=Path, help="authorization outcome record")
    parser.add_argument("--task", default="sympy__sympy-26063")
    args = parser.parse_args()
    if args.mode == "export":
        manifest = export_bundle(Path("artifacts"), args.bundle)
        print(f"Exported {len(manifest['runs'])} recorded investigations to {args.bundle}")
    elif args.mode == "add-demonstration":
        if not args.workflow or not args.outcome:
            parser.error("add-demonstration needs --workflow and --outcome")
        manifest = export_demonstration(
            Path("artifacts"), args.bundle, args.workflow, args.outcome, args.task
        )
        print(f"Bundle now lists {len(manifest['demonstrations'])} separate demonstration(s)")
    else:
        from perfpilot.api.app import create_app

        uvicorn.run(create_app(args.bundle), host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
