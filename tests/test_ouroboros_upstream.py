"""Optional parity tests on a pinned LastKV checkout (llm/src on PYTHONPATH)."""

import pytest

from chimera_tp.platform.frontier.ouroboros.policy import Plan
from chimera_tp.platform.frontier.ouroboros.upstream import _load, replay

pytest.importorskip("lastkv.llm")
torch = pytest.importorskip("torch")


@pytest.fixture
def model():
    torch.set_num_threads(1)
    return _load("cpu", None)


@pytest.mark.parametrize("n", [17, 32])
def test_first_pass_is_unmodified_upstream_and_zero_gate_preserves_it(model, n):
    ids = torch.arange(n)[None, :]
    with torch.inference_mode():
        cache = model(input_ids=ids).past_key_values
    reference = cache.deep if n == 32 else cache.current[-1]
    state, report = replay(model, ids, Plan("zero", 0, n, 8))
    for got, expected in zip(state, reference):
        torch.testing.assert_close(got, expected, atol=0, rtol=0)
    assert report["stop"] == "converged" and report["passes"] == 2


def test_position_lock_and_causal_prefix(model):
    ids = torch.arange(32)[None, :]
    seen = []
    hook = model.rotary_emb.register_forward_pre_hook(lambda _, args: seen.append(args[1].clone()))
    try:
        plan = Plan("loop", 0.2, 32, 4)
        a, info = replay(model, ids, plan, atol=0)
        b, _ = replay(model, ids.remainder(19), plan, atol=0)
    finally:
        hook.remove()
    assert len(seen) == 8 and all(torch.equal(pos, ids) for pos in seen)
    assert info["layer_calls"] == 96 and info["output_tokens"] == 0
    for left, right in zip(a, b):
        torch.testing.assert_close(left[:, :, :19], right[:, :, :19])
        assert not torch.allclose(left[:, :, 19:], right[:, :, 19:])


def test_hooks_unwind_on_failure_and_overlong_prompt_refused(model):
    ids = torch.arange(8)[None, :]
    calls = []

    def fail(_, args):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("sample cancellation")

    plan = Plan("loop", 0.5, 32, 3)
    hook = model.layers[1].register_forward_pre_hook(fail)
    try:
        with pytest.raises(RuntimeError, match="cancellation"):
            replay(model, ids, plan)
    finally:
        hook.remove()
    attn = model.layers[0].self_attn
    assert not attn.k_norm._forward_hooks and not attn.v_proj._forward_hooks
    with pytest.raises(ValueError, match="one"):
        replay(model, torch.arange(33)[None, :], plan)
    _, report = replay(model, ids, plan, budget_ms=0)
    assert report["stop"] == "deadline" and report["passes"] == 1


def test_mmap_plan_drives_actual_upstream(tmp_path, model, monkeypatch):
    from chimera_tp.platform.bios.endocrine import EndocrineSystem
    from chimera_tp.platform.frontier.ouroboros import upstream

    monkeypatch.setattr(upstream, "_load", lambda *_: model)
    path = tmp_path / "test.bin"
    fallback = upstream.benchmark(repeats=1, ring=path)
    assert fallback["max_passes"] == 1 and fallback["orthogonal"] is None
    with EndocrineSystem(path, initial_levels={"cortisol": 1}):
        replayed = upstream.benchmark(repeats=1, ring=path)
        assert replayed["policy"]["valid"] and replayed["alpha"] == 0.2
        assert 2 <= replayed["replay"]["passes"] <= 15
        assert replayed["orthogonal"] is None


def test_streamed_matches_resident_logits_and_kv_under_replay(model):
    from chimera_tp.platform.frontier.ouroboros.recurrence import evaluate
    from chimera_tp.platform.frontier.ouroboros.streamed import Stream

    torch.manual_seed(101)
    head = torch.randn(model.config.vocab_size, model.config.hidden_size)
    table = {"model." + k: v for k, v in model.state_dict().items()}
    table["lm_head.weight"] = head
    stream = Stream(model.config, table.__getitem__, "cpu", torch.float32)
    batches = [torch.arange(34).view(2, 17), torch.arange(32).view(1, 32)]
    expected = []
    reference = []
    plan = Plan("test", 0.2, 32, 3)
    for ids in batches:
        scores = []

        def observe(_, hidden):
            scores.append(torch.nn.functional.linear(hidden[:, -1], head))

        state, info = evaluate(model, ids, plan, check_device=lambda _: None,
                               observe=observe, fixed_passes=True)
        reference.append(state)
        expected.append(scores)
        assert info["passes"] == 3
    with torch.inference_mode():
        x = [stream.embed(ids) for ids in batches]
        state = None
        for i in range(3):
            hidden, state = stream.step(x, state)
            torch.testing.assert_close(stream.logits(hidden, block=17), torch.cat([s[i] for s in expected]))
        for actual, wanted in zip(state, reference):
            for value, target in zip(actual, wanted):
                torch.testing.assert_close(value, target, atol=0, rtol=0)
        with pytest.raises(ValueError, match="mismatched"):
            stream.step(x, state[:1])
