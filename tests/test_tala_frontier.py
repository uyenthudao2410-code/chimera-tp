from concurrent.futures import ThreadPoolExecutor
import json
import random

import pytest

from chimera_tp.platform.frontier import tala_delta as d, tala_exchange as x, tala_godel as g
from chimera_tp.platform.frontier.engine import ChimeraFrontierEngine
from chimera_tp.platform.frontier.tala_memory import FactMemory
from chimera_tp.platform.frontier.tala_rom import AnchorROM
from chimera_tp.platform.frontier.tala_spine import SessionSpine


@pytest.mark.parametrize("base, target", [(b"", b""), (b"", b"new"), (b"old", b""),
                         (b"a", bytes(range(256))*4), ("cũ".encode(), "cữ".encode())])
def test_lossless_frames_and_wrong_receiver(base, target):
    stage = d.make_stage(base, target, 10)
    kw = dict(generation=10, target_sha256=d.digest(target), resolve=lambda _: stage.spill)
    assert len(stage.packet) <= 250
    assert d.restore(base, stage.packet, **kw) == target
    for bad in [dict(kw, generation=9), dict(kw, target_sha256="f"*64)]:
        with pytest.raises(ValueError):
            d.restore(base, stage.packet, **bad)
    with pytest.raises(ValueError):
        d.restore(base+b"!", stage.packet, **kw)
    if stage.spill:
        with pytest.raises(ValueError):
            d.restore(base, stage.packet, **dict(kw, resolve=lambda _: b"wrong"))


def test_every_altered_byte_and_random_splices():
    rng = random.Random(4481)
    for i in range(96):
        base = rng.randbytes(rng.randrange(1024))
        lo, hi = sorted((rng.randrange(len(base)+1), rng.randrange(len(base)+1)))
        value = base[:lo]+rng.randbytes(rng.randrange(400))+base[hi:]
        s = d.make_stage(base, value, i+1)
        kwargs = dict(generation=i+1, target_sha256=d.digest(value), resolve=lambda _: s.spill)
        assert d.restore(base, s.packet, **kwargs) == value
        for off in range(len(s.packet)):
            bad = bytearray(s.packet)
            bad[off] ^= 1
            with pytest.raises(ValueError):
                d.restore(base, bytes(bad), **kwargs)


def test_transactions_conflicts_and_reopen(tmp_path):
    with AnchorROM(tmp_path) as rom:
        rom.pin_many("s", [("a", b"base")])
        with pytest.raises(ValueError):
            rom.pin_many("s", [("b", b"will roll back"), ("a", b"changed")])
        assert rom.inventory() == [d.digest(b"base")]
    def write(data):
        with AnchorROM(tmp_path) as rom:
            try:
                rom.append("s", "a", 1, data)
                return data
            except ValueError:
                return None
    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = list(workers.map(write, (b"x"*400, b"y"*400)))
    assert attempts.count(None) == 1
    winner = next(v for v in attempts if v)
    with AnchorROM(tmp_path) as rom:
        assert rom.append("s", "a", 1, winner).spill == winner
        assert len(rom.inventory()) == 2
        before = list(rom.history("s", "a"))
        with pytest.raises(ValueError, match="out-of-order"):
            rom.append("s", "a", 4, b"z"*400)
        assert list(rom.history("s", "a")) == before and len(rom.inventory()) == 2


def test_exchange_cold_missing_forged_and_replayed(tmp_path):
    with AnchorROM(tmp_path/"a") as src, AnchorROM(tmp_path/"b") as dst:
        src.pin_many("s", [("n", b"anchor")])
        first = src.append("s", "n", 1, b"anchor!")
        blob = b"w"*300
        src.append("s", "n", 2, blob)
        packet = x.offer(src, "s", "n", 2)
        kw = dict(wire=packet["wire"], manifest=packet["manifest"])
        with pytest.raises(KeyError):
            x.accept(dst, "s", "n", **kw)
        assert x.reconcile(src, dst, {key:key for key in src.inventory()})["inserted"] == 2
        with pytest.raises(ValueError, match="out-of-order"):
            x.accept(dst, "s", "n", **kw)
        with pytest.raises(KeyError):
            dst.anchor("s", "n")
        corrupt = dict(packet["wire"], spill=x.encode(b"bad"))
        with pytest.raises(ValueError):
            x.accept(dst, "s", "n", corrupt, packet["manifest"], checkpoint=True)
        with pytest.raises(KeyError):
            dst.anchor("s", "n")
        assert x.accept(dst, "s", "n", **kw, checkpoint=True)["sha256"] == d.digest(blob)
        omitted = x.offer(src, "s", "n", 2, include_spill=False)
        assert x.accept(dst, "s", "n", omitted["wire"], omitted["manifest"])["bytes"] == 300
        assert d.unpack(first.packet)[0] == 1
        assert len(list(dst.history("s", "n"))) == 1


def test_identity_and_chronological_unicode_tail(tmp_path):
    blocks = [dict(layer=2, key="two", content="cũ"), dict(layer=0, key="one", content="rule")]
    with AnchorROM(tmp_path) as rom:
        s = SessionSpine(rom,"a")
        assert s.freeze(blocks) == s.freeze(blocks[::-1])
        old = list(s.messages())
        s.update("two",1,"cữ")
        s.update("one",1,"rule!")
        s.update("two",2,"z"*400)
        rows = list(s.messages())
        assert rows[:2] == old
        assert [(z["key"], z["seq"]) for z in rows[2:]] == [("two",1),("one",1),("two",2)]
        assert rom.get(rows[-1]["object_sha256"]) == b"z"*400
        with pytest.raises(ValueError):
            s.freeze(blocks[:1])
        other = SessionSpine(rom,"b")
        other.freeze([dict(layer=0,key="one",content="different")])
        assert list(other.messages())[0]["text"] == "different"


def test_typed_sheaf_fact_is_immutable(tmp_path):
    with AnchorROM(tmp_path) as rom:
        m = FactMemory(rom,"suite")
        m.record("job",b"original inert log",{"v":1,"pass":True})
        result = m.interpret("job","a",1,{"v":1.0,"pass":True,"unseen":9})
        assert result["unverified"] == ["unseen"]
        assert set(result["conflicts"]) == {"v"}
        assert result["conflicts"]["v"]["obstruction"]["offset_pairing"] != "0"
        with pytest.raises(ValueError):
            m.interpret("job","a",1,{"v":5})
        assert m.interpret("job","b",1,{"v":1})["conflicts"] == {}
        assert m.evidence("job") == b"original inert log"


def test_existing_mnemosyne_record_and_workspace_isolation(tmp_path):
    from chimera_tp.omega_spine.mnemosyne_cortex import MnemosyneCortex

    cortex = MnemosyneCortex(tmp_path / "mnemosyne.db")
    try:
        stored = cortex.record_memory(tier="EPISODIC_TRACE", repo=str(tmp_path), content="build passed locally")
        memory_id = stored["memory_id"]
        with AnchorROM(tmp_path / "rom") as rom:
            memory = FactMemory(rom, "migration")
            result = memory.from_mnemosyne(cortex, memory_id, {"status": 0}, repo_root=tmp_path)
            assert memory.evidence(memory_id) == b"build passed locally"
            assert result["evidence_sha256"] == d.digest(memory.evidence(memory_id))
            with pytest.raises(KeyError):
                memory.from_mnemosyne(cortex, memory_id, {}, repo_root=tmp_path / "another")
    finally:
        cortex.close()


def test_search_verification_and_finite_adversarial_inputs():
    key=b"local-test-key" * 3
    result = g.search(signing_key=key)
    assert g.verify(json.loads(json.dumps(result)), key)
    assert result["work_after"] < g.search(rounds=1)["work_after"]
    for field, value in (("moves",[["L","invalid"]]), ("base_sha256","1"*64), ("work_after",0)):
        bad = dict(result, **{field:value})
        assert not g.verify(bad, key) and not g.verify(bad)
    assert not g.verify(dict(result, history=[]), key)
    assert not g.verify(result, b"a"*32)


def test_silicon_boundaries_value_mixing_and_cpu_fallback(monkeypatch):
    from chimera_tp.platform.frontier import tala_silicon as s, reactor_worker

    monkeypatch.setattr(reactor_worker,"invoke",lambda *a,**k:dict(ok=False,status="deferred",reason="held"))
    bank = [[-128,127,1],[127,-128,0]]
    decoder = [[-128,127],[127,-128],[125,-125]]
    qs = [[-128,127],[127,-128]]
    full = [[sum(z*w for z,w in zip(row,col)) for col in zip(*decoder)] for row in bank]
    expected = [[sum(v*k for v,k in zip(q, key)) for key in full] for q in qs]
    for name in ("scalar","cpu","auto"):
        r=s.scores(bank,decoder,qs,backend=name,gpu_min_products=1)
        assert r["scores"] == expected
    assert r["gpu_fallback"] == "held"
    assert s.mix_values([.25,.75],bank,decoder) == pytest.approx(
        [.25*a+.75*b for a,b in zip(*full)])
    with pytest.raises(ValueError):
        s.scores([[128]],[[0]],[[0]])


def test_weight_only_int4_padding_signs_zeros_and_scale():
    torch = pytest.importorskip("torch")
    from chimera_tp.platform.frontier.tala_int4 import PackedLinear

    layer = torch.nn.Linear(67, 3, bias=False)
    with torch.no_grad():
        layer.weight.copy_(torch.tensor([[0.0]*67, [float(i % 15 - 7) for i in range(67)],
                                         [float(7 - i % 15) for i in range(67)]]))
    q = PackedLinear(layer)
    x = torch.arange(67).reshape(1, 67).float()
    # For a full group the step is exactly one. Reconstruct each tail
    # independently to include both negative nibbles and the padded group.
    oracle = layer.weight.detach().clone()
    for row in oracle:
        for start in range(0, 67, 64):
            tail = row[start:start+64]
            scale = (tail.abs().max()/7).half().float()
            if scale > 0:
                tail.copy_((tail / scale).round().clamp(-7, 7) * scale)
    assert torch.equal(q(x), x @ oracle.T)
    assert q.packed.dtype == torch.uint8 and q.scale.dtype == torch.float16


def test_abi_and_storage_dispatch(tmp_path):
    f=ChimeraFrontierEngine(repo_root=tmp_path)
    assert "tala_infer" in f.open_abi_manifest()["actions"]
    assert f.dispatch("tala_cache_budget")["tala_bytes_per_token"] == 27904
    invalid=f.dispatch("tala_cache_budget",tokens=True)
    assert invalid["ok"] is False
    assert f.dispatch("tala_spine",mode="freeze",session="s",blocks=[
        dict(layer=0,key="rule",content="hold")])["ok"]
    assert f.dispatch("tala_spine",mode="update",session="s",key="rule",generation=1,text="held")["ok"]
    page=f.dispatch("tala_spine",mode="read",session="s",limit=1)
    assert page["next_offset"] == 1 and page["messages"][0]["text"] == "hold"
    assert f.dispatch("tala_spine",mode="read",session="s",offset=1)["messages"][0]["seq"] == 1


def test_shape_bounds_early_and_no_unconfigured_inference(monkeypatch):
    from chimera_tp.platform.frontier import tala_inference as inference
    monkeypatch.delenv("CHIMERA_TALA_HEAD", raising=False)
    assert inference.invoke([[1]])["status"] == "unconfigured"
    with pytest.raises(ValueError):
        inference.invoke([[True]])
    with pytest.raises(ValueError):
        d.make_stage(b"x"*(d.MAX_OBJECT+1),b"",1)


def test_multihunk_top_and_bottom_edits_and_bitflip_rejection(tmp_path):
    lines = [f"def fn_{i}(x): return x + {i}" for i in range(250)]
    base_text = "\n".join(lines) + "\n"
    edited = list(lines)
    edited[3] = "def fn_3(x): return x * 9  # top"
    edited[240] = "def fn_240(x): return x + 777  # bottom"
    target_text = "\n".join(edited) + "\n"
    base_b, target_b = base_text.encode(), target_text.encode()
    stage = d.make_stage(base_b, target_b, 1)
    assert d.unpack_kind(stage.packet) in (b"TA2I", b"TA2R")
    assert len(stage.packet) + len(stage.spill or b"") < len(target_b) // 10
    kw = dict(generation=1, target_sha256=d.digest(target_b), resolve=lambda _: stage.spill)
    assert d.restore(base_b, stage.packet, **kw) == target_b
    for off in range(len(stage.packet)):
        bad = bytearray(stage.packet)
        bad[off] ^= 1
        with pytest.raises(ValueError):
            d.restore(base_b, bytes(bad), **kw)
    with AnchorROM(tmp_path) as rom:
        sp = SessionSpine(rom, "mh")
        sp.freeze([dict(layer=0, key="rule", content="keep"), dict(layer=2, key="src", content=base_text)])
        sp.update("src", 1, target_text)
        msgs = list(sp.messages())
        st = msgs[-1]
        assert st["format"] == "multi_hunk" and st["hunk_count"] == 2
        assert [h["line_start"] for h in st["hunks"]] == [4, 241]


def test_real_sheaf_cycle_nonlocal_and_consistent(tmp_path):
    with AnchorROM(tmp_path) as rom:
        m = FactMemory(rom, "cycles")
        m.record("rss", b"rss_base=42", {"rss": 42})
        m.record_transition("rss", branch="b1", epoch=1, metric="rss_mb", src_state="v0", dst_state="v1", delta=5)
        m.record_transition("rss", branch="b2", epoch=1, metric="rss_mb", src_state="v1", dst_state="v2", delta=10)
        m.record_transition("rss", branch="b3", epoch=1, metric="rss_mb", src_state="v0", dst_state="v2", delta=2)
        bad = m.audit_cycles("rss", metric="rss_mb")
        assert bad["consistent"] is False
        assert bad["pairwise_conflicts"] == []
        assert bad["non_local_cycle_detected"] is True
        assert bad["h1_dimension"] >= 1
        assert len(bad["minimum_cut"]) == 1

        # Consistent cycle: 5 + 10 == 15
        m.record_transition("rss", branch="c1", epoch=1, metric="ok_mb", src_state="v0", dst_state="v1", delta=5)
        m.record_transition("rss", branch="c2", epoch=1, metric="ok_mb", src_state="v1", dst_state="v2", delta=10)
        m.record_transition("rss", branch="c3", epoch=1, metric="ok_mb", src_state="v0", dst_state="v2", delta=15)
        good = m.audit_cycles("rss", metric="ok_mb")
        assert good["consistent"] is True
        assert good["non_local_cycle_detected"] is False


def test_godel_crossover_ozaki_and_concolic_gate():
    r_def = g.search(rounds=4, branches=4, trials=64, concolic_verify=True)
    assert r_def["work_after"] == 13
    assert r_def["concolic_verified"] is True
    assert r_def["crossover_hits"] >= 1
    assert g.verify(r_def)

    r_oz = g.search(target="ozaki_memory", rounds=4, branches=4, trials=64, concolic_verify=True)
    assert r_oz["work_after"] < r_oz["work_before"]
    assert r_oz["concolic_verified"] is True
    assert g.verify(r_oz)


def test_silicon_packed_bank_registration_and_swa_budget():
    from chimera_tp.platform.frontier import tala_cerebellum as tc, tala_silicon as ts

    bank = [[1, -2, 3, 4], [-5, 6, -7, 8], [9, 10, -11, 12]]
    decoder = [[2, -1], [3, 4], [-5, 2], [1, -3]]
    qs = [[7, -2], [-3, 5]]
    reg = ts.register_bank(bank)
    r_pack = ts.scores(bank_id=reg["bank_id"], decoder=decoder, queries=qs, backend="cpu")
    r_ref = ts.scores(bank=bank, decoder=decoder, queries=qs, backend="scalar")
    assert r_pack["ok"] and r_pack["scores"] == r_ref["scores"]

    swa = tc.cache_budget(tokens=65536, rounds=4, scalar_bytes=2, window=2048)
    compact = tc.cache_budget(tokens=65536, rounds=4, scalar_bytes=2, window=2048, profile="cerebellum_s")
    assert swa["tala_mib"] < 250.0 and swa["compression"] > 90.0
    assert compact["tala_mib"] < 100.0


def test_main_chimera_integration_substrate_client_and_mcp(tmp_path):
    import urllib.parse
    from chimera_tp.omega_spine.streamable_mcp import StreamableMcpServer
    from chimera_tp.platform.client import ChimeraClient
    from chimera_tp.platform.substrate import PlatformSubstrate

    class _DummyCfg:
        node_name = "test-win"
        role = "workstation"
        peer_name = ""
        peer_ipv4 = ""
        listen_host = "127.0.0.1"
        listen_port = 9780

    class _DummyDaemon:
        def __init__(self, ops_dir):
            self._ephemeral_mode = True
            self.ops_dir = str(ops_dir)
            self.config = _DummyCfg()
            self.node_name = "test-win"
            self.host = "127.0.0.1"
            self.port = 9780
            self.http_addr = ("127.0.0.1", 9780)

        def record_flow(self, *args, **kwargs):
            return None

        def authenticate_peer_request(self, *args, **kwargs):
            return False

        def active_edge_peer_base(self):
            return ""

        def peer_http_base(self):
            return ""

        def peer_base_url(self):
            return ""

    # 1. PlatformSubstrate REST /v1/frontier/tala/*
    sub = PlatformSubstrate(_DummyDaemon(tmp_path))
    assert sub.capabilities()["cartridges"]["frontier"]["lazy_loaded"] is True
    c_st, b_st = sub.handle_get(urllib.parse.urlparse("/v1/frontier/tala/status"), {})
    assert c_st == 200 and b_st["ok"] is True and b_st["part"] == "XXXVIII_CHIMERA_TALA"
    c_ab, b_ab = sub.handle_post(urllib.parse.urlparse("/v1/frontier/tala/ab"), b"{}", {})
    assert c_ab == 200 and b_ab["ok"] is True and b_ab["schema"] == "chimera.tala.ab.v2"

    # 2. ChimeraClient zero-lock-in offline fallback
    cli = ChimeraClient(app="test_tala", anchor_url="http://127.0.0.1:1", auto_register=False)
    cli.available = False
    assert cli.tala_status()["ok"] is True
    assert cli.tala_dispatch("ab")["ok"] is True

    # 3. Omega-Spine MCP preserves exact 6 eager tools and routes tala_dispatch
    mcp = StreamableMcpServer()
    code_l, body_l, _ = mcp.handle_post(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode("utf-8")
    )
    assert code_l == 200 and len(body_l["result"]["tools"]) == 6
    code_c, body_c, _ = mcp.handle_post(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "chimera_hive_cortex",
                    "arguments": {
                        "action": "tala_dispatch",
                        "repo": str(tmp_path),
                        "tala_action": "tala_ab",
                        "tala_params": {},
                    },
                },
            }
        ).encode("utf-8")
    )
    assert code_c == 200
    payload = json.loads(body_c["result"]["content"][0]["text"])
    assert payload["ok"] is True and payload["schema"] == "chimera.tala.ab.v2"
