"""
ARKA mission control ground station.

    groundstation.config          every operator tunable setting
    groundstation.settings        which settings the dashboard may change, and when
    groundstation.radio_config    the team 055 radio assignment
    groundstation.packet          the Annexure-2 codec
    groundstation.sources         telemetry inputs behind one interface
    groundstation.core            links, merging, state, history, logging
    groundstation.web             the local dashboard
    groundstation.build           a running station from a Config

Nothing here holds settings. Config does.
"""
