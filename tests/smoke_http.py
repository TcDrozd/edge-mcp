"""Run inside the started Compose service with the repository's sample config."""

import json
import os
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
RESOURCE = "https://mcp.example.com/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"


def get_json(path):
    with urllib.request.urlopen(BASE + path, timeout=5) as response:
        return json.load(response)


def check_http():
    assert get_json("/healthz") == {"ok": True}
    assert get_json(METADATA_PATH)["resource"] == RESOURCE
    request = urllib.request.Request(
        BASE + "/mcp",
        data=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}',
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    )
    try:
        urllib.request.urlopen(request, timeout=5)
    except urllib.error.HTTPError as exc:
        assert exc.code == 401, exc.code
        assert f'resource_metadata="https://mcp.example.com{METADATA_PATH}"' in exc.headers["WWW-Authenticate"]
    else:
        raise AssertionError("Unauthenticated MCP request was accepted")


if __name__ == "__main__":
    assert os.getuid() == 10001
    assert os.path.isfile("/data/audit.db")
    check_http()
