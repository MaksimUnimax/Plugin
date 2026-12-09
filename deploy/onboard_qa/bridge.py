import json
import logging
import os
from pathlib import Path

import uvicorn

from infra.mcp_hub.config import Registry
from infra.mcp_hub.security import AuthConfig
from infra.mcp_hub.server import READ_ONLY, REQUEST_ID, build_app, principal
from mcp.server.fastmcp.exceptions import ToolError

HOME = Path("/opt/sellrum-onboard-qa")
PUBLIC_HOST = "mcp-stage.78-17-68-165.sslip.io"
RESOURCE = f"https://{PUBLIC_HOST}/mcp-onboard-qa"
ISSUER = f"https://{PUBLIC_HOST}/issuer-onboard-qa/realms/sellrum-dcr-qa"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("sellrum.onboard.qa")
credential_dir = Path(os.environ["CREDENTIALS_DIRECTORY"])
subjects = frozenset(json.loads((credential_dir / "subjects").read_text()))
auth = AuthConfig(
    issuer=ISSUER,
    jwks_url=ISSUER + "/protocol/openid-connect/certs",
    introspection_url=ISSUER + "/protocol/openid-connect/token/introspect",
    client_id="sellrum-onboard-introspect",
    secret=(credential_dir / "oauth-secret").read_text().strip(),
    grants_path=HOME / "grants.json",
)
registry = Registry(hub="sellrum-onboard-qa", public_url=RESOURCE, nodes={})


def register_tools(mcp, _operations):
    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    def sellrum_onboarding_check() -> dict[str, str]:
        """Check the OAuth connection to Sellrum QA and return a request ID."""
        if principal() not in subjects:
            raise ToolError("The Sellrum QA account is required.")
        request_id = REQUEST_ID.get()
        log.info("request_id=%s tool=sellrum_onboarding_check status=ok", request_id)
        return {"status": "connected", "environment": "sellrum-onboard-qa", "request_id": request_id}


app = build_app(registry, auth, monitor=False, register_tools=register_tools)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=38377, proxy_headers=False, access_log=False)
