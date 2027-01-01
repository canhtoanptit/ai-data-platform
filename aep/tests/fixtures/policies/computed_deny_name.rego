package aep.packs.p1

deny contains name if {
    name := "computed"
    input.context.channel == "teams"
}
