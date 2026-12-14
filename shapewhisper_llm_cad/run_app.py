"""Start the local CAD workbench with the selected Conda interpreter."""

import argparse
import uvicorn


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start the local CAD workbench")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port, access_log=False)
