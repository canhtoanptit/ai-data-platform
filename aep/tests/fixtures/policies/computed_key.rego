package aep.packs.p1

deny contains "never" if {
    some k
    k == concat("", ["auth", "z"])
    data.aep[k].allow == false
}
