"""Run end-to-end checks against the real invoice subprocesses."""
from legacylens import probe, verify


def main():
    arithmetic = verify("float_rounding")
    safe = verify("modern")
    validation = verify("validation")

    for run in (arithmetic, safe, validation):
        assert run["counts"]["cases"] == 24, run["counts"]
        assert run["counts"]["baseline_failures"] == 0, run["counts"]
        assert len(run["candidate"]["baseline_hash"]) == 64

    assert arithmetic["verdict"] == "blocked"
    assert arithmetic["counterexample"]["id"] == "ROU-01"
    assert arithmetic["counterexample"]["baseline"] == {"return": "1.01"}
    assert arithmetic["counterexample"]["candidate"] == {"return": "1.00"}
    assert safe["verdict"] == "review_ready"
    assert safe["counts"]["matches"] == 24
    assert validation["verdict"] == "blocked"
    assert validation["counterexample"]["id"] == "VAL-01"
    assert validation["counterexample"]["baseline"]["error"] == "ValueError"
    assert validation["counterexample"]["candidate"] == {"return": "0.00"}
    assert arithmetic["contract_hash"] == safe["contract_hash"] == validation["contract_hash"]
    assert probe("float_rounding", "1.005", 1)["matches"] is False

    for run in (arithmetic, safe, validation):
        print(run["candidate"]["name"], run["verdict"], run["counts"], sep=" | ")


if __name__ == "__main__":
    main()
