"""Project OS - Streamlit interface."""

from __future__ import annotations

import streamlit as st

from record import KEY_LABELS, key_name
from replay import get_engine, human_ms

st.set_page_config(page_title="Project OS", page_icon="🖱️", layout="centered")

st.markdown(
    """
    <style>
      [data-testid="stDecoration"] { display: none; }
      [data-testid="stHeader"], [data-testid="stAppViewContainer"], .stApp {
        background-image: none !important;
      }
      #MainMenu, [data-testid="stToolbar"], button[kind="header"] { display: none; }
    </style>
    """,
    unsafe_allow_html=True,
)

engine = get_engine()


def flash(kind: str, message: str) -> None:
    st.session_state["_flash"] = (kind, message)


def remember_replay_pick() -> None:
    st.session_state["_replay_pick_saved"] = st.session_state.get("replay_pick")


def remember_replay_speed() -> None:
    st.session_state["_replay_speed_saved"] = st.session_state.get("replay_speed")


def remember_replay_loops() -> None:
    st.session_state["_replay_loops_saved"] = st.session_state.get("replay_loops")


def remember_replay_delay() -> None:
    st.session_state["_replay_delay_saved"] = st.session_state.get("replay_action_delay")


def remember_mouse_interval() -> None:
    value = int(st.session_state.get("mouse_sample_interval", 10))
    st.session_state["_mouse_interval_saved"] = value
    engine.set_mouse_sample_interval_ms(value)


def describe_event(event: dict) -> str:
    if event["type"] == "key":
        name = key_name(int(event.get("vk", 0)), int(event.get("scan", 0)),
                        bool(event.get("extended", False)))
        return f"Key {name} {event['action']}"
    action = event["action"]
    if action == "move":
        return f"Mouse move ({event['x']}, {event['y']})"
    if action == "wheel":
        return f"Mouse wheel {int(event.get('delta', 0)):+d} at ({event['x']}, {event['y']})"
    return f"Mouse {event.get('button', '')} {action} at ({event['x']}, {event['y']})"


def action_lines(feed: dict, limit: int | None = None) -> list[str]:
    scenario = feed.get("scenario") or {}
    events = scenario.get("events", [])
    if not events:
        return []
    count = min(int(feed.get("index", 0)), int(feed.get("total", 0)))
    start = max(0, count - limit) if limit else 0
    lines = []
    size = len(events)
    for number in range(start, count):
        event = events[number % size]
        loop = number // size + 1
        lines.append(f"L{loop} {event['t']:>8.1f} ms  {describe_event(event)}")
    return lines


def render_actions(feed: dict) -> None:
    if feed.get("finished") or feed.get("paused"):
        st.caption(f"{feed.get('status', 'Replay')} · "
                   f"{feed['index']:,} / {feed['total']:,}")
    full = bool(feed.get("finished") or feed.get("paused"))
    lines = action_lines(feed, None if full else 40)
    with st.container(height=320, border=True):
        if lines:
            st.code("\n".join(lines), language=None)
        else:
            st.caption("No actions.")


@st.fragment(run_every=0.1)
def live_actions() -> None:
    feed = engine.replay_feed()
    if feed:
        render_actions(feed)


pending = st.session_state.pop("_flash", None)
if pending:
    (st.success if pending[0] == "success" else st.error)(pending[1])


@st.fragment(run_every=1.0)
def live_status() -> None:
    s = engine.status()
    previous_state = st.session_state.get("_engine_state")
    previous_revision = st.session_state.get("_engine_revision")
    previous_paused = st.session_state.get("_engine_paused")
    st.session_state["_engine_state"] = s["state"]
    st.session_state["_engine_revision"] = s["revision"]
    st.session_state["_engine_paused"] = s["paused"]
    if ((previous_state is not None and previous_state != s["state"])
            or (previous_revision is not None and previous_revision != s["revision"])
            or (previous_paused is not None and previous_paused != s["paused"])):
        st.rerun()

    label = "Paused" if s["paused"] else s["state"].title()
    st.markdown(f"**{label}** · {s['events']:,} events · "
                f"{human_ms(s['duration_ms'])}")
    if s["state"] != "playing":
        st.caption(s["message"])
    if s["last_error"]:
        st.error(s["last_error"])


title, stop = st.columns([4, 1])
with title:
    st.title("Project OS")
    st.caption(f"Mouse & keyboard recorder · "
               f"{KEY_LABELS['toggle_record']} record · "
               f"{KEY_LABELS['play']} replay · "
               f"{KEY_LABELS['pause']} pause · "
               f"{KEY_LABELS['stop']} stop")
with stop:
    st.write("")
    if st.button(f"Stop ({KEY_LABELS['stop']})", key="emergency_stop", width="stretch"):
        engine.stop_all()
        flash("success", engine.status()["message"])
        st.rerun()

live_status()

info = engine.status()
if not info["hook_ok"]:
    st.error(f"Input hooks unavailable: {info['hook_error']}")

tab_record, tab_replay = st.tabs(["Record", "Replay"])

with tab_record:
    status = engine.status()
    is_recording = status["state"] in ("recording", "stopping")
    label = "Stop recording" if is_recording else "Start recording"
    if st.button(f"{label} ({KEY_LABELS['toggle_record']})", type="primary",
                 key="record_toggle",
                 disabled=(not status["hook_ok"] or status["state"] == "stopping"
                           or status["state"] == "playing")):
        if is_recording:
            ok, message = engine.stop_recording()
        else:
            ok, message = engine.start_recording()
        flash("success" if ok else "error", message)
        st.rerun()
    st.text_area("Keyboard test", key="keyboard_test", height=120,
                 label_visibility="collapsed")
    saved_interval = st.session_state.get("_mouse_interval_saved",
                                           engine.mouse_sample_interval_ms())
    try:
        saved_interval = max(1, min(1000, int(saved_interval)))
    except (TypeError, ValueError):
        saved_interval = engine.mouse_sample_interval_ms()
    st.session_state["mouse_sample_interval"] = saved_interval
    st.number_input("Mouse sample interval (ms)", min_value=1, max_value=1000,
                    step=1, key="mouse_sample_interval",
                    on_change=remember_mouse_interval)

with tab_replay:
    status = engine.status()
    rows = sorted(engine.store.list(), key=lambda r: (r["mtime"], r["name"]))
    scenario = None
    if not rows:
        st.caption("No recordings yet.")
    else:
        labels = [f"File {number} ({row['events']:,} events)"
                  for number, row in enumerate(rows, 1)]
        by_label = dict(zip(labels, (row["name"] for row in rows)))
        saved_pick = st.session_state.get("_replay_pick_saved")
        if saved_pick not in labels:
            saved_pick = labels[0]
        st.session_state["replay_pick"] = saved_pick
        picked = st.selectbox("Scenario", labels, key="replay_pick",
                              on_change=remember_replay_pick,
                              label_visibility="collapsed")
        try:
            scenario = engine.store.load(by_label[picked])
        except Exception as exc:
            st.error(f"Could not load scenario: {exc}")

    st.text_area("Replay text", key="replay_text", height=120,
                 label_visibility="collapsed")

    controls = st.columns(3)
    saved_speed = st.session_state.get("_replay_speed_saved", 1.0)
    if saved_speed not in (0.5, 1.0, 2.0):
        saved_speed = 1.0
    st.session_state["replay_speed"] = saved_speed
    speed = controls[0].selectbox(
        "Speed", [0.5, 1.0, 2.0],
        format_func=lambda value: f"{value:g}×",
        key="replay_speed", on_change=remember_replay_speed,
    )
    saved_loops = st.session_state.get("_replay_loops_saved", 1)
    try:
        saved_loops = max(1, min(100, int(saved_loops)))
    except (TypeError, ValueError):
        saved_loops = 1
    st.session_state["replay_loops"] = saved_loops
    loops = controls[1].number_input(
        "Loops", min_value=1, max_value=100, step=1,
        key="replay_loops", on_change=remember_replay_loops,
    )
    saved_delay = st.session_state.get("_replay_delay_saved", 0.0)
    try:
        saved_delay = min(60.0, max(0.0, float(saved_delay)))
    except (TypeError, ValueError):
        saved_delay = 0.0
    st.session_state["replay_action_delay"] = saved_delay
    action_delay = controls[2].number_input(
        "Delay between 2 actions", min_value=0.0, max_value=60.0,
        step=0.1, format="%.1f",
        key="replay_action_delay", on_change=remember_replay_delay,
        help="Seconds between consecutive actions; 0 keeps recorded timing.",
    )

    actions = st.columns(2)
    if actions[0].button(f"Play ({KEY_LABELS['play']})", type="primary",
                         key="play_scenario", width="stretch",
                         disabled=scenario is None or status["state"] != "idle"):
        if scenario is None:
            st.error("Select a scenario first.")
        else:
            ok, message = engine.play(scenario, start_delay=0,
                                      loops=loops, speed=speed,
                                      action_delay=action_delay)
            flash("success" if ok else "error", message)
            st.rerun()

    pause_label = "Resume" if status["paused"] else "Pause"
    if actions[1].button(f"{pause_label} ({KEY_LABELS['pause']})",
                         key="pause_resume", width="stretch",
                         disabled=status["state"] != "playing"):
        ok, message = engine.toggle_pause()
        flash("success" if ok else "error", message)
        st.rerun()

    if scenario:
        recorded = scenario.get("screen", {})
        current = status["screen"]
        detail = (f"{len(scenario['events']):,} events · "
                  f"{human_ms(scenario.get('duration_ms', 0))} · "
                  f"{recorded.get('width', '?')}×{recorded.get('height', '?')}")
        if (recorded.get("width") != current["width"]
                or recorded.get("height") != current["height"]):
            detail += f" → scaled to {current['width']}×{current['height']}"
        st.caption(detail)

    feed = engine.replay_feed()
    if feed:
        if feed.get("finished") or feed.get("paused"):
            render_actions(feed)
        else:
            live_actions()
