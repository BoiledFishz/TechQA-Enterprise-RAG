"""Print a CHAP12_CREDENTIALS_JSON value for a local demo token (full read access, one line).

    $env:CHAP12_CREDENTIALS_JSON = python -m api.chap12_demo_credentials demo

Local use only: choose a real secret and narrower rights for anything reachable by others.
"""

import hashlib
import json
import sys
from typing import get_args

from agents.chap12.contracts import DbOperation


def demo_credentials(token: str) -> str:
    return json.dumps({hashlib.sha256(token.encode()).hexdigest(): {
        "subject_id": "demo", "tenant_id": "local", "allowed_workers": ["rag", "database"],
        "allowed_db_operations": list(get_args(DbOperation)), "allowed_product_ids": ["*"]}})


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1]:
        sys.exit("usage: python -m api.chap12_demo_credentials <token>")
    print(demo_credentials(sys.argv[1]))
