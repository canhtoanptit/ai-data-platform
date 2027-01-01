package aep.packs.p1

default require_approval := false

require_approval := true if input.resource.risk_tier == "R2"
