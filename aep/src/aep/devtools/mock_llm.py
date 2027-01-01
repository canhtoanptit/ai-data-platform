"""A minimal OpenAI-compatible model server for the local stack and end-to-end tests (05 §12).

It sits **behind LiteLLM** as the upstream of every model profile when no provider key is configured, so the
platform's real gateway path — keys, budgets, callbacks — is exercised without a model. WP-0.2 delivers the
skeleton: it answers health checks and refuses every completion, which is enough to prove that a route
reaches it. WP-2.2 adds the fixture files (`evaluations/fixtures/llm/*.yaml` in each pack) and embeddings.

    python -m aep.devtools.mock_llm --port 8090 --fixtures /srv/domain_packs
"""

import argparse
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

# The upstream error LiteLLM passes on. A test looks for this text to prove a profile routes here.
NO_FIXTURE_MESSAGE = "no fixture matched"


def create_app(fixtures_dir: Path | None = None) -> FastAPI:
    """Build the server. `fixtures_dir` is where the packs' fixture files will be read from (WP-2.2)."""
    app = FastAPI(title="aep mock model server", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.fixtures_dir = fixtures_dir

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chat/completions")
    async def chat_completions() -> JSONResponse:
        # 422 rather than 404: the route exists and the request was understood; nothing scripted answers it.
        return JSONResponse(status_code=422, content={"error": {"message": NO_FIXTURE_MESSAGE}})

    @app.post("/v1/embeddings")
    async def embeddings() -> JSONResponse:
        return JSONResponse(
            status_code=501, content={"error": {"message": "embeddings are not implemented by the mock yet"}}
        )

    return app


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m aep.devtools.mock_llm", description="A minimal OpenAI-compatible model server."
    )
    # All interfaces by default: it runs in a container, reached by LiteLLM through the compose network.
    parser.add_argument("--host", default="0.0.0.0", help="address to bind (default: all interfaces)")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--fixtures", type=Path, default=None, help="directory holding the domain packs")
    args = parser.parse_args(argv)
    uvicorn.run(create_app(args.fixtures), host=args.host, port=args.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
