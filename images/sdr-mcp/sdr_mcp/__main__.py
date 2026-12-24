import logging
import os
import sys

import uvicorn

from .server import create_app

token = os.environ.get("SDR_MCP_TOKEN", "").strip()
if len(token) < 32:
    sys.exit("SDR_MCP_TOKEN must be set to at least 32 characters")
# rtl_* runs are not worth a line per pipe event.
logging.getLogger("asyncio").setLevel(logging.WARNING)
uvicorn.run(create_app(token), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
