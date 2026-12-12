import importlib
import json
import sys


def observe(invoice, case):
    try:
        return {"return": invoice(case["amount"], case["quantity"])}
    except Exception as error:
        return {"error": type(error).__name__, "message": str(error)}


if __name__ == "__main__":
    # The parent supplies a fixed bundled module name.
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
    module = importlib.import_module(sys.argv[1])
    print(json.dumps([observe(module.invoice, case) for case in json.load(sys.stdin)]))
