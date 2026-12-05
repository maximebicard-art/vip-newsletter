#!/usr/bin/env python3
"""Editorial volume, music eligibility and maintained annual dates."""

MAX_ITEMS = {
    "events": 6,
    "industryNews": 12,
    "ambassadors": 6,
    "partnerships": 6,
    "castings": 6,
    "filmProjects": 4,
    "tvProjects": 4,
    "inTheaters": 5,
    "newMusic": 5,
    "tvPremieres": 4,
}

MUSIC_RELEASE_SIGNALS = [
    "new album", "debut album", "releases album", "album out",
    "drops new", "new single", "drops single", "out now", "new song",
    "shares new", "release date", "album drops", "announces album", "new ep",
    "new music", "music video", "drops video",
]

# A list prevents same-name events in different years overwriting each other.
SEMI_STATIC_EVENTS = [
    ("British Fashion Awards", "2026-12-07"),
    ("Golden Globe Awards", "2027-01-10"),
    ("Pitti Uomo", "2027-01-12"),
    ("Milan Men's Fashion Week", "2027-01-13"),
    ("Paris Men's Fashion Week", "2027-01-19"),
    ("Sundance Film Festival", "2027-01-21"),
    ("Paris Haute Couture Week", "2027-01-25"),
    ("Copenhagen Fashion Week", "2027-02-03"),
    ("Berlinale", "2027-02-10"),
    ("New York Fashion Week", "2027-02-11"),
    ("London Fashion Week", "2027-02-19"),
    ("BAFTA Film Awards", "2027-02-21"),
    ("Milan Fashion Week", "2027-02-23"),
    ("Paris Fashion Week", "2027-03-01"),
    ("Academy Awards (Oscars)", "2027-03-14"),
    ("Cannes Film Festival", "2027-05-11"),
    ("Tribeca Film Festival", "2027-06-02"),
    ("Tony Awards", "2027-06-13"),
]
