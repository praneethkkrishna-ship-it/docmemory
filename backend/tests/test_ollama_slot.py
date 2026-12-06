"""The Ollama slot lets chat answers go before queued background model calls."""
import threading
import time

from app.haystack_engine import PrioritySlot, _priority, ollama_priority


def test_priority_caller_goes_before_waiting_background_calls():
    slot = PrioritySlot(1)
    order: list[str] = []
    release = threading.Event()

    def background(name, hold=None):
        with slot:
            order.append(name)
            if hold:
                hold.wait(5)

    def answer():
        with ollama_priority():
            with slot:
                order.append("answer")

    running = threading.Thread(target=background, args=("bg-running", release))
    running.start()
    time.sleep(0.05)                       # bg-running now holds the only slot
    queued = [threading.Thread(target=background, args=(f"bg-{i}",)) for i in range(3)]
    for t in queued:
        t.start()
    time.sleep(0.05)                       # three background calls are waiting
    a = threading.Thread(target=answer)
    a.start()
    time.sleep(0.05)
    release.set()
    for t in [running, a, *queued]:
        t.join(5)
    assert order[0] == "bg-running"
    assert order[1] == "answer"            # waited only for the call already running
    assert sorted(order[2:]) == ["bg-0", "bg-1", "bg-2"]


def test_priority_flag_is_scoped():
    assert _priority.get() is False
    with ollama_priority():
        assert _priority.get() is True
    assert _priority.get() is False


def test_slot_limits_parallel_calls():
    slot = PrioritySlot(2)
    active, peak, lock = [0], [0], threading.Lock()

    def call():
        with slot:
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.02)
            with lock:
                active[0] -= 1

    ts = [threading.Thread(target=call) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    assert peak[0] == 2


def test_background_waits_while_an_answer_is_in_progress():
    slot = PrioritySlot(1)
    done = threading.Event()

    def background():
        with slot:
            done.set()

    slot.begin_priority()                  # an answer is between two of its model calls
    t = threading.Thread(target=background)
    t.start()
    assert not done.wait(0.2)              # the slot is free, but background work stays paused
    slot.end_priority()
    assert done.wait(2)
    t.join(2)


def test_loose_citations_from_small_models_are_normalized():
    from app.agent import _normalize_cites

    assert _normalize_cites("**Passage P1** shows the budget") == "[P1] shows the budget"
    assert _normalize_cites("see passages P2 and P3.") == "see [P2, P3]."
    assert _normalize_cites("over plan (P1, P4).") == "over plan [P1, P4]."
    assert _normalize_cites("already [P1] fine") == "already [P1] fine"


def test_bare_refs_to_retrieved_passages_become_citations():
    from app.agent import _bracket_bare_refs, _normalize_cites

    known = {"P1": {}, "P2": {}}
    text = _bracket_bare_refs(_normalize_cites("From P1 (budget.xlsx): over plan. See [P2]. P9 is unknown."), known)
    assert text == "From [P1] (budget.xlsx): over plan. See [P2]. P9 is unknown."


def test_stop_check_raises_only_for_stopped_message():
    import pytest
    from app import jobs
    tok = jobs.current_message.set("m-stop-1")
    try:
        jobs.check_stop()  # not stopped yet
        jobs.request_stop("m-stop-1")
        with pytest.raises(jobs.PermanentJobError):
            jobs.check_stop()
    finally:
        jobs.current_message.reset(tok)
    jobs.check_stop()  # outside an answer: never raises
