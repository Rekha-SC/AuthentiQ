"""
mcp_server.py — the same three questions, offered as MCP tools.

MCP (Model Context Protocol) is an open standard that lets AI applications and
agents call outside tools in one common way. The REST API (connector_api.py) is
how AuthentiQ's own backend talks to employers; this MCP server lets an AI agent
(for example AuthentiQ's Gen AI report writer, or an HR assistant) ask the same
questions as "tools" without custom integration code.

Both call the SAME ConnectorService, so the rules, validation and access log are
identical. The MCP server can never answer more than the REST API can.

Security: the server runs as a local process started by the AI client (stdio).
It refuses to start unless the AUTHENTIQ_CONNECTOR_KEY environment variable holds
the employer's valid connector API key.

Run (normally the AI client starts it):
    set AUTHENTIQ_CONNECTOR_KEY=<key>          (Windows;  export ... on Mac/Linux)
    python -m employer_node.mcp_server ORB
"""
import os
import sys

from mcp.server.fastmcp import FastMCP

from employer_node.connector_service import ConnectorService

API_KEY_ENVIRONMENT_VARIABLE = "AUTHENTIQ_CONNECTOR_KEY"
NOT_FOUND = {"found": False, "detail": "No sealed record for this AuthentiQ ID"}


def create_mcp_server(company_code: str, api_key: str | None) -> FastMCP:
    service = ConnectorService(company_code)
    if not service.is_authorised(api_key):
        service.log_access("mcp_start", None, "refused_bad_key")
        raise PermissionError("Missing or invalid connector API key; MCP server not started")

    mcp_server = FastMCP(f"{company_code} employer connector", log_level="WARNING")

    @mcp_server.tool()
    def get_sealed_record(authentiq_id: str, consent_token: str) -> dict:
        """Return the stored field hashes and both signatures for one AuthentiQ ID. Never personal data.
        Needs a consent token issued by AuthentiQ for this ID."""
        return service.get_sealed_record(authentiq_id, consent_token) or NOT_FOUND

    @mcp_server.tool()
    def compare_fields(authentiq_id: str, field_hashes: dict[str, str], consent_token: str) -> dict:
        """For each field hash sent, answer 'match' or 'mismatch' against the sealed record."""
        return service.compare_fields(authentiq_id, field_hashes, consent_token) or NOT_FOUND

    @mcp_server.tool()
    def check_identity(authentiq_id: str, pan_hash: str, consent_token: str) -> dict:
        """Answer whether this PAN hash belongs to the person the AuthentiQ ID was issued to."""
        return service.check_identity(authentiq_id, pan_hash, consent_token) or NOT_FOUND

    return mcp_server


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m employer_node.mcp_server <COMPANY_CODE>")
    create_mcp_server(sys.argv[1], os.environ.get(API_KEY_ENVIRONMENT_VARIABLE)).run()   # stdio transport
