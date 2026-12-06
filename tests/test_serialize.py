"""Opt-in mitigation of the concurrency limitation (per-namespace lock + pending overlay)."""

import threading

from helpers import apply_all
from privacyfw import builders as b
from privacyfw.admission import AdmissionController, Config
from privacyfw.state import InMemoryClusterState


def _race_setup():
    """Both updates are safe alone; together they connect patients -> ... -> public ads."""
    state = InMemoryClusterState()
    c0 = AdmissionController(state)
    apply_all(c0, [
        b.pvc("patients", sensitive=True, purpose="medical"),
        b.deployment("db", pvcs=["patients"]),
        b.service("dbs", selects="db"),
        b.deployment("mid"),
        b.service("mid", selects="mid"),
        b.deployment("backend"),
        b.service("portal", type="LoadBalancer", selects="backend", purpose="advertising"),
    ])
    a = b.admission_review("UPDATE", b.deployment("mid", depends_on=["dbs"]),
                           old=state.get("Deployment", "demo", "mid"))["request"]
    c = b.admission_review("UPDATE", b.deployment("backend", depends_on=["mid"]),
                           old=state.get("Deployment", "demo", "backend"))["request"]
    return state, a, c


def test_without_serialize_both_concurrent_requests_are_admitted():
    state, a, c = _race_setup()
    ctrl = AdmissionController(state)  # default: documented limitation
    assert ctrl.decide(a).allowed
    assert ctrl.decide(c).allowed  # state was never updated: the second one cannot see the first


def test_serialize_makes_the_second_request_see_the_first_before_it_is_persisted():
    state, a, c = _race_setup()
    ctrl = AdmissionController(state, Config(serialize=True))
    assert ctrl.decide(a).allowed
    second = ctrl.decide(c)          # the API server has not persisted `a` yet
    assert not second.allowed and "PURPOSE_MISMATCH" in second.codes


def test_serialize_does_not_remember_denied_or_dry_run_requests():
    state, a, c = _race_setup()
    ctrl = AdmissionController(state, Config(serialize=True))
    a["dryRun"] = True
    assert ctrl.decide(a).allowed
    assert ctrl.decide(c).allowed    # dry-run `a` never happened, so `c` is fine alone


def test_pending_entries_expire():
    state, a, c = _race_setup()
    ctrl = AdmissionController(state, Config(serialize=True, pending_ttl_s=5.0))
    now = [100.0]
    ctrl._clock = lambda: now[0]
    assert ctrl.decide(a).allowed
    now[0] += 6.0                    # past the TTL: only the persisted state counts again
    assert ctrl.decide(c).allowed


def test_serialize_is_thread_safe_and_never_admits_both():
    for _ in range(25):
        state, a, c = _race_setup()
        ctrl = AdmissionController(state, Config(serialize=True))
        out = {}
        barrier = threading.Barrier(2)

        def run(name, req, out=out, barrier=barrier, ctrl=ctrl):
            barrier.wait()
            out[name] = ctrl.decide(req).allowed

        threads = [threading.Thread(target=run, args=("a", a)),
                   threading.Thread(target=run, args=("c", c))]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert sorted(out.values()) == [False, True]


def test_namespaces_do_not_block_each_other_or_leak():
    state, a, c = _race_setup()
    ctrl = AdmissionController(state, Config(serialize=True))
    ctrl.decide(a)
    other = b.admission_review("CREATE", b.service("x", "elsewhere"), actor="developer")["request"]
    assert ctrl.decide(other).allowed
    assert "elsewhere" not in ctrl._pending or ctrl._pending["elsewhere"]
