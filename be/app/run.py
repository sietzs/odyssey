from __future__ import annotations

import uvicorn

from .config import ENV_PATH, load_settings


def main() -> None:
    settings = load_settings()
    print(f"Odyssey Workspace: http://{settings.host}:{settings.port}/")
    print(f"Configuration: {ENV_PATH}")
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, workers=1, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
