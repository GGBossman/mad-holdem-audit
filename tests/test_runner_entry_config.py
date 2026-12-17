"""The operator entry point must pick the lane from the config and refuse an unsafe first run.

The production gap (docs/HANDOFF.md #3, docs/PRODUCTION-PLAN.md): `runner.py main()` built
`MockTee(cfg["_tee_key"])` unconditionally, so a run configured with a real model still anchored
LOCAL mock receipts. The verifier's SIGNER/MODEL checks then reject the table, or worse, an
operator anchors a run nobody can prove. These tests pin the two halves of the fix:

  * choose/build the tee+model from the config: mock table -> MockTee+MockModel, real model ->
    ReceiptTee+ZeroGModel (classes patched; nothing leaves the process);
  * refuse to start, with a message an operator can act on, when the pair cannot be genuine.

Every refusal test here failed on 1376ce7: the old main() never looked at the table and always
built MockTee, so nothing was refused.
"""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import canon  # noqa: E402
import runner as r  # noqa: E402

OPERATOR_KEY = "4c0883a69102937d6231471b5dbb6204fe5129617082792ae468d01a3f362318"
TEE_KEY = "3f7d9c1eaa5b0a7a1c2c9c7d1f5a2b3c4d5e6f708192a3b4c5d6e7f8091a2b3c"
TABLE = "0x" + "aa" * 20
VERIFIER = "0x" + "bb" * 20
TEE_SIGNER = "0x" + "cc" * 20
MOCK_MODEL_ID = "mock/policy-v1"
REAL_MODEL = "glm-5.3-flash"
PROMPTS = {str(i): f"Seat {i}: play tight, value-bet the nuts, never bluff a dry side pot." for i in range(6)}
PARAMS = {"max_tokens": 96, "seed_policy": "fixed", "temperature": 0.7, "top_p": 0.95}
SEED = "0x" + "11" * 32


def config(**over) -> dict:
    cfg = {
        "rpc": "http://127.0.0.1:8660",
        "chain": "anvil",
        "chain_id": 31337,
        "table": TABLE,
        "verifier": VERIFIER,
        "model": "mock",
        "tee_mode": "mock",
        "provider_address": None,
        "priority_fee_wei": 0,
        "operator_key_env": "MAD_OPERATOR_KEY",
        "tee_key_env": "MAD_TEE_KEY",
        "artifacts_dir": "/tmp/mad-holdem-operator-test",
        "max_hands": 45,
        "seed": SEED,
        "prompts": dict(PROMPTS),
        "params": dict(PARAMS),
    }
    cfg.update(over)
    return cfg


def real_config(**over) -> dict:
    base = dict(model=REAL_MODEL, tee_mode="receipt",
                provider_address="0x" + "dd" * 20, tee_key_env=None)
    base.update(over)
    return config(**base)


def write(tmp_path, cfg, name="operator.json") -> str:
    path = tmp_path / name
    path.write_text(json.dumps(cfg))
    return str(path)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("MAD_OPERATOR_KEY", OPERATOR_KEY)
    monkeypatch.setenv("MAD_TEE_KEY", TEE_KEY)
    monkeypatch.delenv("ZERO_G_API_KEY", raising=False)
    monkeypatch.delenv("0G_API_KEY", raising=False)


# --------------------------------------------------------------------------- fake chain


class _Fn:
    def __init__(self, value):
        self.value = value

    def call(self):
        return self.value


class _Functions:
    def __init__(self, values):
        self._values = values

    def __getattr__(self, name):
        if name not in self._values:
            raise AssertionError(f"the runner read {name}, which this test did not provide")
        value = self._values[name]
        return lambda *a, **k: _Fn(value(*a, **k) if callable(value) else value)


class FakeContract:
    def __init__(self, **values):
        self.functions = _Functions(values)


def chain_with(table=None, verifier=None, code=b"\x60"):
    """A Chain stand-in that answers eth_getCode and the two contracts main() reads."""
    table = table if table is not None else dict(
        sealedAt=1, MODEL_ID=canon.keccak256(MOCK_MODEL_ID.encode()),
        PARAMS_HASH=canon.keccak256(canon.canonical_json_bytes(PARAMS)),
        seed=bytes.fromhex(SEED[2:]),
        promptHashOf=lambda seat: canon.keccak256(PROMPTS[str(seat)].encode()),
    )
    verifier = verifier if verifier is not None else dict(TEE_SIGNER=TEE_SIGNER, TABLE=TABLE)
    contracts = {"PromptTable": FakeContract(**table), "ReceiptVerifier": FakeContract(**verifier)}

    class Chain:
        def __init__(self, rpc, key, verbose=True, priority_fee_wei=None):
            self.rpc, self.key, self.priority_fee_wei = rpc, key, priority_fee_wei
            self.w3 = SimpleNamespace(eth=SimpleNamespace(get_code=lambda addr: code))

        def contract(self, address, name):
            return contracts[name]

    return Chain


# --------------------------------------------------------------------------- fake lane


def install_lane(monkeypatch):
    """Patch the four lane classes + Runner with recorders and return the build log."""
    built = []

    def cls(name):
        class Recorder:
            def __init__(self, *a, **k):
                self.args, self.kwargs = a, k
                built.append((name, a, k))

            def run(self, **k):
                built.append((name, "run", k))
        Recorder.__name__ = name
        Recorder.__qualname__ = name
        Recorder.name = {"MockModel": MOCK_MODEL_ID, "ZeroGModel": "0g"}.get(name, name)
        Recorder.turns = 0
        return Recorder

    for name in ("MockTee", "MockModel", "ZeroGModel", "ReceiptTee"):
        monkeypatch.setattr(r, name, cls(name))
    monkeypatch.setattr(r, "Chain", chain_with())
    monkeypatch.setattr(r, "Runner", cls("Runner"))
    return built


def run_main(monkeypatch, tmp_path, cfg):
    built = install_lane(monkeypatch)
    assert r.main(["--config", write(tmp_path, cfg)]) == 0
    return built


def refusal(monkeypatch, tmp_path, cfg, capsys) -> str:
    install_lane(monkeypatch)
    path = write(tmp_path, cfg)
    with pytest.raises(SystemExit) as exc:
        r.main(["--config", path])
    assert exc.value.code not in (0, None), "a refusal must exit non-zero"
    return str(exc.value)


# --------------------------------------------------------------------------- (1) lane wiring


def test_a_mock_table_gets_the_mock_pair(monkeypatch, tmp_path):
    built = run_main(monkeypatch, tmp_path, config())
    assert built[0][0] == "MockTee", f"mock table got {built[0][0]}"
    assert built[1][0] == "MockModel", f"mock table got model {built[1][0]}"
    assert not any(name in ("ReceiptTee", "ZeroGModel") for name, _, _ in built)


def test_a_real_model_gets_the_receipt_pair(monkeypatch, tmp_path, capsys):
    cfg = real_config()
    built = install_lane(monkeypatch)
    monkeypatch.setenv("ZERO_G_API_KEY", "test-key-not-used")
    # The table has to have committed the real model, exactly like a sealed production table.
    monkeypatch.setattr(r, "Chain", chain_with(table=dict(
        sealedAt=1, MODEL_ID=canon.keccak256(REAL_MODEL.encode()),
        PARAMS_HASH=canon.keccak256(canon.canonical_json_bytes(PARAMS)),
        seed=bytes.fromhex(SEED[2:]),
        promptHashOf=lambda seat: canon.keccak256(PROMPTS[str(seat)].encode()),
    )))
    r.main(["--config", write(tmp_path, cfg)])

    names = [n for n, _, _ in built]
    assert names[:2] == ["ZeroGModel", "ReceiptTee"], f"built {names}"
    assert "MockTee" not in names and "MockModel" not in names, f"built {names}"
    _, args, kwargs = built[0]
    assert kwargs["model"] == REAL_MODEL
    assert kwargs["provider_address"] == cfg["provider_address"]
    _, args, _ = built[1]
    assert args[0].__class__.__name__ == "ZeroGModel", args
    assert args[1].lower() == TEE_SIGNER.lower(), args
    assert any(n == "Runner" for n, _, _ in built)
    line = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("runner: tee=")]
    assert line and "ReceiptTee" in line[0] and "ZeroGModel" in line[0], line
    assert REAL_MODEL in line[0], line


def test_the_mock_key_reaches_only_the_mock_tee(monkeypatch, tmp_path):
    built = run_main(monkeypatch, tmp_path, config())
    _, args, _ = built[0]
    assert args == (TEE_KEY,), "MockTee must still be built from the configured tee key"


def test_the_start_line_names_the_pair_and_the_model(monkeypatch, tmp_path, capsys):
    run_main(monkeypatch, tmp_path, config())
    out = capsys.readouterr().out
    line = [ln for ln in out.splitlines() if ln.startswith("runner: tee=")]
    assert line, f"no lane line printed; got {out!r}"
    assert "MockTee" in line[0] and "MockModel" in line[0] and MOCK_MODEL_ID in line[0]


# --------------------------------------------------------------------------- (2) refusals


def test_a_real_model_without_an_api_key_is_refused(monkeypatch, tmp_path, capsys):
    msg = refusal(monkeypatch, tmp_path, real_config(), capsys)
    assert REAL_MODEL in msg and "ZERO_G_API_KEY" in msg, msg


def test_receipt_mode_without_a_provider_address_is_refused(monkeypatch, tmp_path, capsys):
    cfg = real_config(provider_address=None)
    monkeypatch.setenv("ZERO_G_API_KEY", "test-key-not-used")
    msg = refusal(monkeypatch, tmp_path, cfg, capsys)
    assert "provider_address" in msg, msg


def test_a_real_model_on_a_mock_tee_is_refused(monkeypatch, tmp_path, capsys):
    """Anchoring local signatures over a real model is the exact accident this change prevents."""
    cfg = real_config(tee_mode="mock", tee_key_env="MAD_TEE_KEY")
    monkeypatch.setenv("ZERO_G_API_KEY", "test-key-not-used")
    msg = refusal(monkeypatch, tmp_path, cfg, capsys)
    assert "receipt" in msg and "tee_mode" in msg, msg


def test_a_missing_table_is_refused(monkeypatch, tmp_path, capsys):
    install_lane(monkeypatch)
    monkeypatch.setattr(r, "Chain", chain_with(code=b""))
    with pytest.raises(SystemExit) as exc:
        r.main(["--config", write(tmp_path, config())])
    assert exc.value.code not in (0, None)
    msg = str(exc.value)
    assert TABLE in msg and "no contract" in msg, msg


def test_an_unsealed_table_is_refused(monkeypatch, tmp_path, capsys):
    install_lane(monkeypatch)
    monkeypatch.setattr(r, "Chain", chain_with(table=dict(
        sealedAt=0, MODEL_ID=canon.keccak256(MOCK_MODEL_ID.encode()),
        PARAMS_HASH=canon.keccak256(canon.canonical_json_bytes(PARAMS)),
        seed=bytes.fromhex(SEED[2:]),
    )))
    with pytest.raises(SystemExit) as exc:
        r.main(["--config", write(tmp_path, config())])
    assert exc.value.code not in (0, None)
    assert "not sealed" in str(exc.value), str(exc.value)


@pytest.mark.parametrize("field, value, needle", [
    ("model", REAL_MODEL, "MODEL_ID"),
    ("params", dict(PARAMS, max_tokens=2500), "PARAMS_HASH"),
    ("seed", "0x" + "22" * 32, "seed"),
    ("prompts", dict(PROMPTS, **{"3": "a different strategy"}), "promptHashOf"),
])
def test_a_config_that_does_not_match_the_sealed_table_is_refused(monkeypatch, tmp_path, capsys,
                                                                 field, value, needle):
    if field == "model":
        cfg = real_config()
        monkeypatch.setenv("ZERO_G_API_KEY", "test-key-not-used")
    else:
        cfg = config(**{field: value})
    msg = refusal(monkeypatch, tmp_path, cfg, capsys)
    assert needle in msg, msg


# --------------------------------------------------------------------------- (3) load_config


def _load_error(tmp_path, cfg, monkeypatch, capsys, name="operator.json") -> str:
    path = write(tmp_path, cfg, name)
    with pytest.raises(SystemExit) as exc:
        r.load_config(path)
    assert exc.value.code not in (0, None)
    msg = str(exc.value)
    assert name in msg, f"error must name the file: {msg}"
    return msg


@pytest.mark.parametrize("key, value", [
    ("rpc", "ws://127.0.0.1:8660"),
    ("chain", ""),
    ("chain_id", "31337"),
    ("table", "0xnot-an-address"),
    ("verifier", ""),
    ("model", ""),
    ("tee_mode", "tee"),
    ("provider_address", "0x1234"),
    ("priority_fee_wei", -1),
    ("operator_key_env", ""),
    ("artifacts_dir", ""),
    ("max_hands", 0),
    ("max_hands", 46),
    ("seed", "0x1234"),
    ("params", dict(PARAMS, max_tokens=0)),
    ("params", "not-an-object"),
])
def test_load_config_names_the_file_and_key(tmp_path, monkeypatch, capsys, key, value):
    msg = _load_error(tmp_path, config(**{key: value}), monkeypatch, capsys)
    assert key in msg, f"error must name the key {key}: {msg}"


def test_load_config_names_a_missing_key(tmp_path, monkeypatch, capsys):
    cfg = config()
    del cfg["rpc"]
    msg = _load_error(tmp_path, cfg, monkeypatch, capsys)
    assert "rpc" in msg and "required" in msg, msg


def test_load_config_rejects_a_missing_prompt_seat(tmp_path, monkeypatch, capsys):
    prompts = dict(PROMPTS)
    del prompts["4"]
    msg = _load_error(tmp_path, config(prompts=prompts), monkeypatch, capsys)
    assert "prompts" in msg and "4" in msg, msg


def test_load_config_rejects_invalid_json(tmp_path, monkeypatch, capsys):
    path = tmp_path / "broken.json"
    path.write_text("{not json")
    with pytest.raises(SystemExit) as exc:
        r.load_config(str(path))
    assert exc.value.code not in (0, None)
    assert "broken.json" in str(exc.value)


def test_load_config_refuses_a_bad_operator_key_without_echoing_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MAD_OPERATOR_KEY", "this-is-not-a-private-key")
    msg = _load_error(tmp_path, config(), monkeypatch, capsys)
    assert "MAD_OPERATOR_KEY" in msg
    assert "this-is-not-a-private-key" not in msg, "the config error echoed the key value"


def test_load_config_never_echoes_a_valid_private_key(tmp_path, monkeypatch, capsys):
    built = run_main(monkeypatch, tmp_path, config())
    out = capsys.readouterr()
    assert OPERATOR_KEY not in (out.out + out.err)
    assert TEE_KEY not in (out.out + out.err)
    assert built, "main() did not build a lane"


def test_the_example_config_loads(tmp_path, monkeypatch, capsys):
    """configs/operator.example.json is the documented schema; it must pass its own validator."""
    example = os.path.join(ROOT, "configs", "operator.example.json")
    cfg = json.loads(open(example).read())
    assert cfg["tee_mode"] in ("mock", "receipt")
    # The example is the production receipt shape; load_config needs the operator key only
    # (the 0G key is a run-time refusal in choose_lane, not a schema rule).
    monkeypatch.setenv(cfg["operator_key_env"], OPERATOR_KEY)
    if cfg.get("tee_key_env"):
        monkeypatch.setenv(cfg["tee_key_env"], TEE_KEY)
    loaded = r.load_config(example)
    assert loaded["table"] == cfg["table"]
