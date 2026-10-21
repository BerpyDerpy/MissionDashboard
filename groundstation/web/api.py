"""
Turning a GroundStation snapshot into something a browser can render.

All the thinking still happens in Python. This module flattens the station's
state into plain JSON, and the page draws exactly what it is given. The browser
decides nothing: it does not compute staleness, it does not derive mission
state, and it does not know what a packet is.

Chart series are sent whole rather than incrementally, because a browser that
has been open for an hour and a browser that just connected must show the same
history. A full competition flight is around 1200 packets, so a complete series
is a few tens of kilobytes and is only sent a few times a second.
"""

# Above this, series are thinned by stride. A whole flight sits well under it,
# so a normal flight is never decimated and the apogee is never sampled away.
MAX_CHART_POINTS = 1500

ASCENT_STATE = 3

# The page used to keep its own copy of these, which is how a rename in Python
# quietly left the display showing the old name. There is one source now.
from ..packet import MAX_STATE, MIN_STATE, STATE_NAMES  # noqa: E402

STATE_LIST = [STATE_NAMES[code] for code in range(MIN_STATE, MAX_STATE + 1)]

DEFAULT_VEHICLE_MASS_KG = 4.2
DEFAULT_THRUST_WINDOW_S = 8.0
GRAVITY = 9.80665
# A little of the pad is kept on the left of the thrust plot so the trace starts
# from a visible baseline rather than jumping in mid climb.
THRUST_LEAD_IN_S = 1.0

CHART_SPECS = [
    {
        "key": "altitude",
        "label": "Altitude",
        "unit": "m",
        "primary": True,
        "series": [{"field": "altitude", "label": "Altitude"}],
    },
    {
        # Derived, not telemetered. See thrust_series for what that costs.
        "key": "thrust",
        "label": "Thrust",
        "unit": "N",
        "primary": True,
        "derived": True,
        "series": [{"field": None, "label": "Thrust"}],
    },
    {
        "key": "pressure",
        "label": "Pressure",
        "unit": "Pa",
        "series": [{"field": "pressure", "label": "Pressure"}],
    },
    {
        "key": "temperature",
        "label": "Temperature",
        "unit": "C",
        "series": [{"field": "temperature", "label": "Temperature"}],
    },
    {
        # Three series sharing one axis because they share units. Two measures
        # of different scale would need two charts, never a second y axis.
        "key": "accel",
        "label": "Acceleration",
        "unit": "m/s2",
        "series": [
            {"field": "accel_x", "label": "X"},
            {"field": "accel_y", "label": "Y"},
            {"field": "accel_z", "label": "Z"},
        ],
    },
    {
        "key": "gyro",
        "label": "Spin rate",
        "unit": "deg/s",
        "series": [{"field": "gyro_spin_rate", "label": "Spin"}],
    },
]

PACKET_FIELDS = [
    "team_id",
    "timestamp",
    "packet_count",
    "altitude",
    "pressure",
    "temperature",
    "voltage",
    "gnss_time",
    "gnss_lat",
    "gnss_lon",
    "gnss_alt",
    "gnss_sats",
    "accel_x",
    "accel_y",
    "accel_z",
    "gyro_spin_rate",
    "fsw_state",
]


def packet_to_dict(packet):
    if packet is None:
        return None

    values = {name: getattr(packet, name) for name in PACKET_FIELDS}
    values["state_name"] = packet.state_name
    values["pitch"] = packet.pitch
    values["roll"] = packet.roll
    values["yaw"] = packet.yaw
    values["optional"] = dict(packet.optional)
    return values


def thin(points, limit=MAX_CHART_POINTS):
    """Reduce a series to at most limit points, always keeping the last."""
    if len(points) <= limit:
        return points

    stride = len(points) // limit + 1
    reduced = points[::stride]
    if reduced[-1] is not points[-1]:
        reduced.append(points[-1])
    return reduced


def thrust_series(
    history,
    mass_kg=DEFAULT_VEHICLE_MASS_KG,
    launch_timestamp=None,
    window_s=DEFAULT_THRUST_WINDOW_S,
):
    """Estimate thrust from the axial accelerometer.

    Annexure-2 has no thrust field, so this is derived, and the derivation is
    worth stating plainly because the plot is only as honest as its assumptions.

    An accelerometer measures specific force, which excludes gravity. In free
    flight the axial specific force is (thrust - drag) / mass, so

        thrust = mass * ACCEL_Z + drag

    and this drops the drag term. During the burn that is a small error, a few
    per cent while the vehicle is still slow. It also treats mass as constant
    when propellant is being consumed, so late burn thrust reads slightly low.

    It is wrong in one place that matters: ON THE PAD the launch rail supplies a
    normal force and the accelerometer reads +1 g, so the formula reports about
    one vehicle weight of thrust from a motor that is not lit. That is why the
    plot windows itself to the launch, and why the lead in is short.
    """
    if launch_timestamp is None:
        return []

    first = launch_timestamp - THRUST_LEAD_IN_S
    last = launch_timestamp + window_s

    points = []
    for _, packet in history.entries:
        if packet.accel_z is None:
            continue
        if packet.timestamp < first or packet.timestamp > last:
            continue
        points.append((packet.timestamp, mass_kg * packet.accel_z))
    return points


def burn_summary(points, launch_timestamp=None):
    """Peak thrust and total impulse, from the derived curve.

    Two things are deliberately excluded.

    The pre-ignition lead in is dropped. It sits at one vehicle weight from the
    launch rail, which is positive, so leaving it in counted the pad as part of
    the burn and added its area to the impulse. That inflation happened to
    offset some of the drag underestimate below, and an error that cancels by
    accident is worse than one that is simply stated.

    The coast after burnout is dropped, by integrating the positive part only.
    Once the motor is out the trace goes negative under drag, which is real but
    is not thrust.

    What remains still reads low, because the drag term is neglected
    throughout. Against the simulator's known 900 Ns motor this reports about
    827 Ns, an 8 per cent underestimate. Treat the figure as a floor.
    """
    if launch_timestamp is not None:
        points = [(t, v) for t, v in points if t >= launch_timestamp]

    if not points:
        return {"peak_n": None, "impulse_ns": None, "burn_s": None}

    peak = max(value for _, value in points)

    impulse = 0.0
    burning_from = None
    burning_to = None
    for index in range(1, len(points)):
        (t0, f0), (t1, f1) = points[index - 1], points[index]
        step = t1 - t0
        if step <= 0:
            continue
        low, high = max(f0, 0.0), max(f1, 0.0)
        if low > 0.0 or high > 0.0:
            impulse += 0.5 * (low + high) * step
            if burning_from is None:
                burning_from = t0
            burning_to = t1

    burn = None
    if burning_from is not None and burning_to is not None:
        burn = burning_to - burning_from

    return {
        "peak_n": round(peak, 1),
        "impulse_ns": round(impulse, 1),
        "burn_s": None if burn is None else round(burn, 2),
    }


def build_charts(
    history,
    limit=MAX_CHART_POINTS,
    mass_kg=DEFAULT_VEHICLE_MASS_KG,
    launch_timestamp=None,
    thrust_window_s=DEFAULT_THRUST_WINDOW_S,
):
    charts = []
    for spec in CHART_SPECS:
        chart = {
            "key": spec["key"],
            "label": spec["label"],
            "unit": spec["unit"],
            "primary": spec.get("primary", False),
        }

        if spec.get("derived"):
            points = thin(
                thrust_series(history, mass_kg, launch_timestamp, thrust_window_s),
                limit,
            )
            chart["series"] = [{"label": "Thrust", "points": points}]
            chart["summary"] = burn_summary(points, launch_timestamp)
            chart["derived_from"] = (
                "mass %.2f kg times axial acceleration, drag neglected" % mass_kg
            )
            # Before ignition the trace sits at one vehicle weight, which is the
            # launch rail holding the vehicle up rather than any thrust. Stating
            # the expected value turns that artifact into a useful check: if the
            # baseline is not this number, the accelerometer needs zeroing.
            chart["pad_baseline_n"] = round(mass_kg * GRAVITY, 1)
        else:
            chart["series"] = [
                {
                    "label": entry["label"],
                    "points": thin(history.series(entry["field"]), limit),
                }
                for entry in spec["series"]
            ]

        charts.append(chart)
    return charts


def launch_timestamp(station):
    """The packet TIMESTAMP at which the vehicle first entered ASCENT.

    None before launch. Used to anchor both mission elapsed time and the
    thrust plot's window.
    """
    for transition in station.mission.transitions:
        if transition.to_code == ASCENT_STATE:
            return transition.packet_timestamp
    return None


def mission_elapsed(station):
    """Seconds since the vehicle entered ASCENT, from telemetry alone.

    Derived from the packet TIMESTAMP rather than the ground clock, because
    mission elapsed time is a property of the flight, not of the dashboard.
    Returns None before launch.
    """
    launched_at = launch_timestamp(station)
    if launched_at is None:
        return None

    latest = station.history.latest
    if latest is None:
        return None
    return max(0.0, latest.timestamp - launched_at)


def build_payload(station, now, include_charts=True, max_points=MAX_CHART_POINTS):
    """The whole world, as JSON safe primitives."""
    snapshot = station.snapshot(now)
    packet = snapshot["telemetry"]["packet"]
    config = getattr(station, "config", None)

    payload = {
        "now": now,
        "team_id": snapshot["team_id"],
        "states": STATE_LIST,
        "links": snapshot["links"],
        "aggregators": snapshot["aggregators"],
        "mission": snapshot["mission"],
        "log": snapshot["log"],
        "commands": snapshot["commands"],
        "control": snapshot["control"],
        "shutoff": snapshot["shutoff"],
        "rejects": snapshot["rejects"],
        "source_faults": snapshot["source_faults"],
        "telemetry": {
            "packet": packet_to_dict(packet),
            "age": snapshot["telemetry"]["age"],
            "current": snapshot["telemetry"]["current"],
            "lost": snapshot["telemetry"]["lost"],
            "packets": snapshot["telemetry"]["packets"],
            "max_altitude": snapshot["telemetry"]["max_altitude"],
            "met": mission_elapsed(station),
        },
    }

    if include_charts:
        payload["charts"] = build_charts(
            station.history,
            max_points,
            mass_kg=getattr(config, "vehicle_mass_kg", DEFAULT_VEHICLE_MASS_KG),
            launch_timestamp=launch_timestamp(station),
            thrust_window_s=getattr(
                config, "thrust_window_s", DEFAULT_THRUST_WINDOW_S
            ),
        )

    return payload
