# Stateful invariants and property-based tests

Use this brief when a change touches critical stateful logic or any behavior with
invariants (a state machine, a queue, a ledger, a permission boundary).

## 1. Model the state transitions explicitly

List the states and events, then fill in what each event does in each state, including
the transitions that must be rejected. Anything not listed as valid is an illegal
transition: it must fail and leave state and observable outputs unchanged.

| From | Event | Next | Observable effect |
| --- | --- | --- | --- |
| idle | start | running | accepts one job, emits `started` |
| running | finish | done | records the result, emits `done` |
| running | start | running | rejected: error, state unchanged |
| done | * | done | rejected: error, state unchanged |

For every valid transition, assert the next state and the observable output (return
value, stored state, emitted event, error text or exit code). For every illegal
transition, assert that it is rejected and that stored data and counters are unchanged.

## 2. Write a minimal Hypothesis property test

State each invariant as a rule over arbitrary event sequences, then generate those
sequences with Hypothesis. Minimal example:

```python
from hypothesis import given
from hypothesis import strategies as st


@given(events=st.lists(st.sampled_from(["start", "finish", "reset"]), max_size=50))
def test_invariant_holds_for_any_event_sequence(events):
    machine = StateMachine()
    for event in events:
        before = machine.snapshot()
        try:
            machine.apply(event)
        except InvalidTransition:
            # Rejected events must be side-effect free.
            assert machine.snapshot() == before
            continue
        assert machine.invariant_holds()
    assert machine.snapshot().total_processed >= 0
```

Adapt names and events to the code under change. Prefer a small set of properties:
conservation (nothing is lost or invented), monotonic counters, illegal transitions
never mutate state, and equivalent inputs produce the same result. Let Hypothesis find
failing sequences instead of hand-picking only a few examples.

## 3. Reminders

- Assert observable behavior through the public interface, not private fields.
- Cover every valid transition and every illegal transition named in the table.
- Keep a failing generated sequence as a deterministic regression test.
- Run the focused property tests within the task budget and report failures with the
  shrunk sequence.
