"""V2 loop (behind `--loop v2`). Nothing on the v1 path imports this package: `steerai.run`
imports it only inside the `--loop v2` branch."""

from __future__ import annotations


def ready(step: int) -> bool:
    """Whether the v2 loop is built through `step` (packet §7): False while any interface of
    that step or an earlier one is still a stub. Reads the stub registry only; it calls nothing
    live."""
    from steerai.loop2 import (  # noqa: F401, PLC0415 - importing registers each module's stubs
        act_guards,
        act_port,
        act_types,
        actuate,
        affordances,
        aim,
        ask_console,
        batch,
        cache_watch,
        chain_eval,
        chain_eval_s4,
        chain_pages,
        chain_rerun,
        choose_probe,
        claims,
        cli,
        commit_scan,
        consent,
        controller,
        decide_port,
        decision,
        focus_hit,
        form,
        frame_noise,
        gate_key,
        gate_ledger,
        goal_check_latency,
        guards,
        history,
        identity_cost,
        ime_gate,
        ladder,
        layer_b2,
        ledger_start,
        listing,
        live_world,
        loop,
        owned,
        price,
        prompt_inputs,
        query,
        record,
        runner,
        send_class,
        send_judge,
        send_shape,
        send_verdict,
        session_set,
        stage1,
        stage1_expected,
        stage2,
        stage2_expected,
        stage2a,
        stage4_expected,
        step4_endings,
        task,
        text,
        tiers,
        turn_trace,
        unstick_probe,
        verify,
        wal,
        wording_pins,
        world_ports,
    )
    from steerai.loop2._stub import PENDING_STEP  # noqa: PLC0415 - after the modules registered

    return not any(stub_step <= step for stub_step in PENDING_STEP.values())
