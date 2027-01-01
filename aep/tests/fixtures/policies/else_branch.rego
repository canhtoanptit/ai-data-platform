package aep.packs.p1

require_approval if {
    input.resource.risk_tier == "R2"
} else := false
