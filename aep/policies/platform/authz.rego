# Placeholder until the baseline policy of 04 §4.3 arrives (WP-3.1). It denies everything, so a stack that
# runs before the real bundle is built is closed, never open.
package aep.authz

decision := {
	"allow": false,
	"reasons": ["policy.not_installed"],
	"obligations": {},
	"policy_revision": "bootstrap",
}
