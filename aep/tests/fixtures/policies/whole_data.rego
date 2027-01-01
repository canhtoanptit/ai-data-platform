package aep.packs.p1

deny contains "never" if {
    everything := data
    everything.aep.authz.allow == false
}
