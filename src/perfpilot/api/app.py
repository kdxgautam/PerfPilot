"""Versioned local evidence API. No runner or provider is imported here."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

ID = re.compile(r"^[0-9a-f]{32}$")

# The built dashboard loads only same-origin scripts, styles and API data. Inline styles stay
# allowed because chart and layout libraries set style attributes.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class Bundle:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve(strict=True)
        self.manifest = self._load_manifest()
        self.demonstrations = list(self.manifest.get("demonstrations", []))
        self.runs = {row["id"] for row in [*self.manifest["runs"], *self.demonstrations]}

    def _safe(self, name: str) -> Path:
        if name not in self.manifest["files"] or name.startswith("/") or ".." in Path(name).parts:
            raise ValueError("Unapproved bundle entry")
        path = self.root / name
        for parent in (path, *path.parents):
            if parent == self.root:
                break
            if parent.is_symlink():
                raise ValueError("Symlink bundle entry")
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(self.root) or not resolved.is_file():
            raise ValueError("Bundle entry outside root")
        return resolved

    def _load_manifest(self) -> dict[str, Any]:
        path = self.root / "manifest.json"
        if path.is_symlink():
            raise ValueError("Symlink manifest")
        data: dict[str, Any] = json.loads(path.read_text())
        if data.get("schema_version") != 1 or data.get("kind") != "recorded_evaluation_evidence":
            raise ValueError("Unsupported evidence bundle")
        return data

    def read(self, name: str) -> dict[str, Any]:
        try:
            path = self._safe(name)
            if path.stat().st_size > 4 * 1024 * 1024:
                raise ValueError("Bundle response too large")
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != self.manifest["files"][name]:
                raise ValueError("Bundle digest mismatch")
            value: dict[str, Any] = json.loads(raw)
            return value
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
            raise HTTPException(
                status_code=503, detail="Evidence unavailable or invalid"
            ) from error

    def run(self, run_id: str) -> dict[str, Any]:
        if not ID.fullmatch(run_id) or run_id not in self.runs:
            raise HTTPException(status_code=404, detail="Unknown investigation")
        return self.read(f"runs/{run_id}.json")


def create_app(bundle_root: Path | None = None) -> FastAPI:
    root = bundle_root or Path(os.environ.get("PERFPILOT_DEMO_BUNDLE", "artifacts/m11-demo"))
    bundle = Bundle(root)
    app = FastAPI(title="PerfPilot evidence API", version="1.0", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.api_route("/api/v1/health", methods=["GET", "HEAD"])
    def health() -> dict[str, Any]:
        return {"schema_version": 1, "status": "ready", "mode": "historical_evidence"}

    @app.get("/api/v1/overview")
    def overview() -> dict[str, Any]:
        return bundle.read("overview.json")

    @app.get("/api/v1/investigations")
    def investigations() -> dict[str, Any]:
        # "items" stays the three-case evaluation; separate demonstrations are listed apart.
        return {
            "schema_version": 1,
            "items": bundle.manifest["runs"],
            "demonstrations": bundle.demonstrations,
        }

    @app.get("/api/v1/demonstrations")
    def demonstrations() -> dict[str, Any]:
        if "demonstrations.json" not in bundle.manifest["files"]:
            return {"schema_version": 1, "items": []}
        return bundle.read("demonstrations.json")

    @app.get("/api/v1/investigations/{run_id}")
    def investigation(run_id: str) -> dict[str, Any]:
        item = bundle.run(run_id)
        return {
            k: v
            for k, v in item.items()
            if k not in {"events", "profile", "retrieval", "sources", "candidates"}
        }

    @app.get("/api/v1/investigations/{run_id}/timeline")
    def timeline(
        run_id: str, offset: int = Query(0, ge=0), limit: int = Query(40, ge=1, le=100)
    ) -> dict[str, Any]:
        events = bundle.run(run_id)["events"]
        return {
            "schema_version": 1,
            "items": events[offset : offset + limit],
            "total": len(events),
            "next_offset": offset + limit if offset + limit < len(events) else None,
        }

    @app.get("/api/v1/investigations/{run_id}/profile")
    def profile(
        run_id: str,
        sort: str = "self",
        offset: int = Query(0, ge=0),
        limit: int = Query(40, ge=1, le=100),
    ) -> dict[str, Any]:
        item = bundle.run(run_id)["profile"]
        if sort not in {"self", "cumulative"}:
            raise HTTPException(status_code=422, detail="Invalid profile ranking")
        key = "self_seconds" if sort == "self" else "cumulative_seconds"
        rows = sorted(item["functions"], key=lambda f: -f[key])
        ids = {f["identity"]["id"] for f in rows[offset : offset + limit]}
        identities = {f["identity"]["id"]: f["identity"] for f in item["functions"]}
        edges = [
            {
                **edge,
                "caller_name": identities[edge["caller_id"]]["name"],
                "callee_name": identities[edge["callee_id"]]["name"],
            }
            for edge in item["edges"]
            if edge["caller_id"] in ids or edge["callee_id"] in ids
        ][:200]
        return {
            "schema_version": 1,
            "status": item["status"],
            "total_profile_seconds": item["total_profile_seconds"],
            "truncated": item["truncated"],
            "items": rows[offset : offset + limit],
            "total": len(rows),
            "edges": edges,
        }

    @app.get("/api/v1/investigations/{run_id}/retrieval")
    def retrieval(run_id: str) -> dict[str, Any]:
        return {"schema_version": 1, **bundle.run(run_id)["retrieval"]}

    @app.get("/api/v1/investigations/{run_id}/sources/{source_id}")
    def source(run_id: str, source_id: str) -> dict[str, Any]:
        sources = bundle.run(run_id)["sources"]
        if source_id not in sources:
            raise HTTPException(status_code=404, detail="Unknown source reference")
        return {"schema_version": 1, **sources[source_id]}

    @app.get("/api/v1/investigations/{run_id}/candidates")
    def candidates(run_id: str) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "items": [
                {k: v for k, v in item.items() if k not in {"patch", "initial", "final"}}
                for item in bundle.run(run_id)["candidates"]
            ],
        }

    @app.get("/api/v1/investigations/{run_id}/candidates/{candidate_id}")
    def candidate(run_id: str, candidate_id: int) -> dict[str, Any]:
        items = bundle.run(run_id)["candidates"]
        if candidate_id < 1 or candidate_id > len(items):
            raise HTTPException(status_code=404, detail="Unknown candidate")
        return {"schema_version": 1, **items[candidate_id - 1]}

    @app.get("/api/v1/evaluation")
    def evaluation() -> dict[str, Any]:
        return bundle.read("overview.json")

    @app.get("/api/v1/retrieval/evaluation")
    def retrieval_evaluation() -> dict[str, Any]:
        return bundle.read("retrieval-evaluation.json")

    @app.get("/api/v1/safety")
    def safety() -> dict[str, Any]:
        return bundle.read("safety.json")

    @app.get("/api/v1/usage")
    def usage() -> dict[str, Any]:
        return bundle.read("usage.json")

    static_root = os.environ.get("PERFPILOT_STATIC_ROOT")
    if static_root:
        static = Path(static_root).resolve(strict=True)

        assets = static / "assets"
        not_found = HTTPException(status_code=404, detail="Not found")

        @app.api_route("/{asset_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        def frontend(asset_path: str) -> FileResponse:
            if asset_path == "api" or asset_path.startswith("api/"):
                raise not_found
            try:
                candidate = (static / asset_path).resolve()
                if not candidate.is_relative_to(static):
                    raise not_found
                if not candidate.is_file():
                    # Only extensionless dashboard routes fall back to the application shell;
                    # a missing script or asset must not be answered with HTML.
                    last = asset_path.rstrip("/").rpartition("/")[2]
                    if asset_path.startswith("assets/") or asset_path == "assets" or "." in last:
                        raise not_found
                    candidate = static / "index.html"
                    if not candidate.is_file():
                        raise not_found
            except (OSError, ValueError) as error:
                raise not_found from error
            # Vite asset names are content-hashed; the shell must be revalidated after deploys.
            cache = (
                "public, max-age=31536000, immutable"
                if candidate.is_relative_to(assets)
                else "no-cache"
            )
            return FileResponse(candidate, headers={"Cache-Control": cache})

    return app
