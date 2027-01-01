package aep.packs.sample_pack

# Purchase orders may not be requested through an external chat channel.
deny contains "po_external_channel" if {
    startswith(input.resource.id, "procurement.")
    input.context.channel in {"teams", "slack"}
}

default require_approval := false
