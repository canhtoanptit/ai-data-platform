# The sample pack's one rule (usecases/01 §1.5), alone: the validator (rule SF9) and `aep policies test` run
# this file with policy.rego. It is not copied into the served bundle — only policy.rego is — so no test rule
# ever sits under data.aep.packs; the baseline's own tests cover what it makes of a pack's reason.
package aep.packs.sample_pack_test

import data.aep.packs.sample_pack

purchase_order(channel) := {
    "resource": {"type": "capability", "id": "procurement.purchase_order.create"},
    "context": {"channel": channel},
}

test_purchase_order_from_an_external_chat_channel_is_denied if {
    "po_external_channel" in sample_pack.deny with input as purchase_order("teams")
    "po_external_channel" in sample_pack.deny with input as purchase_order("slack")
}

test_an_internal_channel_is_unaffected if {
    count(sample_pack.deny) == 0 with input as purchase_order("portal")
    count(sample_pack.deny) == 0 with input as purchase_order("api")
}

test_another_capability_is_unaffected if {
    weather := {"resource": {"type": "capability", "id": "weather.current.read"}, "context": {"channel": "teams"}}
    count(sample_pack.deny) == 0 with input as weather
}

test_the_pack_never_asks_for_approval if {
    sample_pack.require_approval == false with input as purchase_order("teams")
}
