"""Smoke test internal Bridge endpoints, never print token or individual rows."""
import json
import os
from urllib.request import Request, urlopen


def get(path):
    request = Request("http://127.0.0.1:8100" + path,
                      headers={"Authorization": "Bearer " + os.environ["BRIDGE_SERVICE_TOKEN"]})
    with urlopen(request, timeout=30) as response:
        return json.load(response)


print("SGO:", get("/health/ready"))
print("Pagamentos:", get("/v1/payment-orders/health/ready"))
page = get("/v1/payment-orders/?limit=10")
print("Primeira pagina:", {"items": len(page["items"]), "scanned": page["scanned"],
                            "has_continuation": page["next_after_id"] is not None})
if page["next_after_id"] is not None:
    second = get("/v1/payment-orders/?limit=10&after_id=" + str(page["next_after_id"]))
    print("Segunda pagina:", {"items": len(second["items"]), "scanned": second["scanned"],
                               "has_continuation": second["next_after_id"] is not None})
