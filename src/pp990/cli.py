"""Command-line entry point.

uv run pp990 serve          # REST API at /api, Gradio UI at /ui (default)
uv run pp990 serve --port 8000 --host 127.0.0.1
uv run pp990 search "princeton"
uv run pp990 save 210634501 --years 202406 202306
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import TYPE_CHECKING

from pp990.config import get_settings
from pp990.service import ResearchService

if TYPE_CHECKING:
    from fastapi import FastAPI


def build_app(service: ResearchService) -> FastAPI:
    import gradio as gr
    from fastapi.responses import RedirectResponse

    from pp990.api import create_api
    from pp990.ui.gradio_app import UI_CSS, build_ui

    app = create_api(service)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/ui")

    return gr.mount_gradio_app(app, build_ui(service), path="/ui", css=UI_CSS)


def _serve(args: argparse.Namespace, service: ResearchService) -> None:
    import uvicorn

    print(f"Database: {service.repo.db_path}")
    print(f"UI:  http://{args.host}:{args.port}/ui")
    print(f"API: http://{args.host}:{args.port}/docs")
    uvicorn.run(build_app(service), host=args.host, port=args.port)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pp990", description="ProPublica 990 research tool")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="Run the web UI and REST API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=7860)

    search = sub.add_parser("search", help="Search organizations")
    search.add_argument("query")
    search.add_argument("--state")
    search.add_argument("--page", type=int, default=0)

    save = sub.add_parser("save", help="Save an organization by EIN")
    save.add_argument("ein")
    save.add_argument("--years", nargs="*", type=int, help="YYYYMM tax periods (default: all)")
    save.add_argument("--no-schedules", action="store_true")

    fetch = sub.add_parser("download-missing", help="Download XML for saved years that lack it")
    fetch.add_argument("--ein", help="Only this organization")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    service = ResearchService.from_settings(get_settings())
    refreshed = service.refresh_parsed_data()
    if refreshed:
        print(f"Re-read {sum(o.ok for o in refreshed)} saved XML file(s) with the updated parser")

    if args.command in (None, "serve"):
        if args.command is None:
            args = parser.parse_args(["serve"])
        _serve(args, service)
    elif args.command == "search":
        result = service.search(args.query, page=args.page, state=args.state)
        for org in result.organizations:
            print(f"{org.ein:>10}  {org.name}  ({org.city}, {org.state})")
        print(f"-- {result.total_results} results, page {result.cur_page + 1}/{result.num_pages}")
    elif args.command == "save":
        report = service.save(args.ein, args.years or None, include_schedules=not args.no_schedules)
        print(report.summary)
        print(json.dumps([y.model_dump() for y in report.years], indent=2))
    elif args.command == "download-missing":
        for outcome in service.download_missing(args.ein):
            print(("OK   " if outcome.ok else "MISS ") + f"{outcome.source}: {outcome.message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
