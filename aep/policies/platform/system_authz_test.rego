# The engine's interface policy (04 §4.5): what is served, and that nothing else is. Run by `aep policies test`
# where the bundle is assembled; not copied into the served bundle. The running engine is asked the same by
# tests/e2e (test_the_engine_refuses_writes) and tests/integration/test_engine_interface.py.
package system.authz_test

import data.system.authz

served(method, path) if authz.allow with input as {"method": method, "path": path, "identity": null}

test_the_decision_is_served if {
	served("POST", ["v1", "data", "aep", "authz", "decision"])
}

test_the_bundle_description_is_served if {
	served("GET", ["v1", "data", "aep", "meta"])
	served("GET", ["v1", "data", "aep", "meta", "revision"])
	served("GET", ["v1", "data", "aep", "meta", "pack_policies"])
}

test_health_and_metrics_are_served if {
	served("GET", ["health"])
	served("GET", ["metrics"])
}

test_nothing_is_written if {
	not served("PUT", ["v1", "policies", "x"])
	not served("PUT", ["v1", "policies", "platform", "authz.rego"])
	not served("DELETE", ["v1", "policies", "x"])
	not served("PUT", ["v1", "data", "x"])
	not served("PATCH", ["v1", "data", "x"])
	not served("DELETE", ["v1", "data", "x"])
	not served("PUT", ["v1", "data", "aep", "meta"])
	not served("PATCH", ["v1", "data", "aep", "meta", "revision"])
	not served("POST", ["v1", "data", "aep", "meta"])
}

test_nothing_else_is_read if {
	not served("GET", ["v1", "policies"])
	not served("GET", ["v1", "policies", "x"])
	not served("GET", ["v1", "data"])
	not served("GET", ["v1", "data", "aep"])
	not served("GET", ["v1", "data", "aep", "authz", "allow"])
	not served("GET", ["v1", "data", "aep", "authz", "decision"])
	not served("GET", ["v1", "data", "aep", "metadata"])
	not served("GET", ["v1", "data", "aep", "packs"])
	not served("GET", ["v1", "data", "system", "authz"])
	not served("GET", ["v1", "config"])
	not served("GET", ["v1", "status"])
	not served("POST", ["v1", "data", "aep", "authz", "allow"])
	not served("POST", ["v1", "data", "aep", "authz"])
	not served("POST", ["v1", "data"])
	not served("POST", ["v1", "compile"])
	not served("POST", ["v1", "query"])
	not served("GET", ["v1", "query"])
	not served("POST", [])
	not served("GET", [])
	not served("GET", ["health", "bundles"])
}

test_an_input_without_a_method_or_path_is_refused if {
	not authz.allow with input as {}
	not authz.allow with input as {"method": "POST"}
	not authz.allow with input as {"path": ["health"]}
}
