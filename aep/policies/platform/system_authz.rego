# The engine's own interface policy of 04 §4.5, verbatim below this header (tests/unit/test_policy_bundle.py
# compares the two). The engine runs with `--authorization=basic` (deploy/compose/aep.yml, the CI job), so every
# call to its REST interface is decided here first: a decision, the bundle's description, health and metrics
# are served; every write, list, other read and ad-hoc query is answered 401.
package system.authz

# The engine's own interface (04 §4.5). The platform asks for a decision and reads the
# bundle's description; a probe reads /health and a scraper /metrics. Nothing else is served
# to anyone: no policy and no data can be written, listed or read through the interface —
# rules arrive in the bundle and by no other way.
default allow := false

allow if {
    input.method == "POST"
    input.path == ["v1", "data", "aep", "authz", "decision"]
}

allow if {
    input.method == "GET"
    array.slice(input.path, 0, 4) == ["v1", "data", "aep", "meta"]
}

allow if {
    input.method == "GET"
    input.path in {["health"], ["metrics"]}
}
