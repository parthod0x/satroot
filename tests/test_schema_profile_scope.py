"""A profile's required fields belong to its genesis, not to every record.

The engine stamps `profile` and `profile_mode` on every record of a profiled
ledger. The published schema keyed each profile's genesis requirements on
`profile` alone, so every transfer, mint and burn of such a ledger failed
`satroot validate` with "'service_scope' is a required property" while
replay accepted the same records. Any third party validating a real
machine-credit ledger against the schema rejected it at record 1.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

import satroot1 as sr  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((REPO / "protocol" / "satroot1.schema.json").read_text(encoding="utf-8"))
REGISTRY = json.loads((REPO / "protocol" / "satroot1.profile-registry.json").read_text(encoding="utf-8"))
PROFILES = [(p["profile"], p["profile_mode"], p["required_genesis_fields"]) for p in REGISTRY["profiles"]]
ROOT = "11" * 32 + ":0"
PREV = "sha256:" + "22" * 32


def _validator():
    return jsonschema.Draft202012Validator(SCHEMA)


def _value_for(field: str) -> str:
    """A value the schema's own rule for `field` accepts."""
    rule = SCHEMA["properties"][field]
    for candidate in (rule.get("enum") or []) + ["xx", "XX", "x"]:
        if not list(jsonschema.Draft202012Validator(rule).iter_errors(candidate)):
            return candidate
    raise AssertionError(f"no test value satisfies the schema rule for {field}: {rule}")


def _genesis(profile: str, mode: str, fields) -> dict:
    record = {
        "protocol": "SATROOT-1", "version": "0.1", "action": "genesis", "root_id": ROOT,
        "sequence": 0, "symbol": "TEST1", "name": "Test", "decimals": 0,
        "max_supply": "1000", "mint_authority": "issuer", "transfer_model": "account-ledger",
        "initial_balances": {"issuer": "1000"}, "profile": profile, "profile_mode": mode,
    }
    for field in fields:
        record[field] = _value_for(field)
    return record


def _later(profile: str, mode: str, action: str) -> dict:
    """A non-genesis record as the engine writes it: profile stamped, no genesis fields."""
    record = {
        "protocol": "SATROOT-1", "version": "0.1", "action": action, "root_id": ROOT,
        "sequence": 1, "prev_event_id": PREV, "signer": "issuer", "signature": "demo",
        "signature_scheme": "demo", "profile": profile, "profile_mode": mode,
    }
    if action == "mint":
        record.update(to="issuer", amount="5")
    elif action == "transfer":
        record.update({"from": "issuer", "to": "agent", "amount": "5"})
    elif action == "burn":
        record.update({"from": "issuer", "amount": "5"})
    return record


@pytest.mark.parametrize("profile,mode,fields", PROFILES, ids=[p[0] for p in PROFILES])
def test_every_profiles_genesis_validates(profile, mode, fields):
    assert not list(_validator().iter_errors(_genesis(profile, mode, fields)))


@pytest.mark.parametrize("action", ["mint", "transfer", "burn"])
@pytest.mark.parametrize("profile,mode,fields", PROFILES, ids=[p[0] for p in PROFILES])
def test_later_records_of_a_profiled_ledger_validate(profile, mode, fields, action):
    errors = [e.message for e in _validator().iter_errors(_later(profile, mode, action))]
    assert not errors, errors


@pytest.mark.parametrize("profile,mode,fields", PROFILES, ids=[p[0] for p in PROFILES])
def test_a_profiled_genesis_still_requires_every_profile_field(profile, mode, fields):
    """The fix narrows where the rule applies; it must not loosen the genesis."""
    for missing in fields:
        record = _genesis(profile, mode, fields)
        del record[missing]
        messages = [e.message for e in _validator().iter_errors(record)]
        assert any(missing in m for m in messages), (missing, messages)


def test_a_profiled_genesis_still_pins_its_mode():
    profile, _, fields = next(p for p in PROFILES if p[0] == "SATROOT-MACHINE-1")
    record = _genesis(profile, "single-receipt", fields)
    assert list(_validator().iter_errors(record))


def test_a_real_signed_machine_credit_ledger_validates_end_to_end():
    """Built by the engine itself, the way satledger builds one, then schema-checked."""
    genesis = sr.scaffold_genesis_record(
        symbol="CRBOT1", name="probe", root_id=sr.build_scaffold_root_id(),
        mint_authority="issuer", decimals=0, initial_balance="1000",
        profile=sr.MACHINE_DEMO_CATALOG_PROFILE,
        profile_fields=dict(sr.MACHINE_DEMO_CATALOG_FIELD_DEFAULTS),
    )
    keys = {"issuer": "issuer-key", "bot": "bot-key"}
    private = sr.generate_ed25519_private_keys(list(keys.values()))
    signer = sr.make_ed25519_signer(private)
    verifier = sr.make_ed25519_verifier(sr.derive_ed25519_public_keys(private))
    genesis = sr.bind_genesis_keys(genesis, keys)
    events = [sr.sign_event_record(genesis, scheme="ed25519", key_id="issuer-key", signer=signer)]
    for action, who, extra in (
        ("transfer", "issuer", {"from_account": "issuer", "to_account": "bot", "amount": "100"}),
        ("burn", "bot", {"from_account": "bot", "amount": "7"}),
        ("mint", "issuer", {"to_account": "bot", "amount": "50"}),
    ):
        event = sr.scaffold_event_from_ledger(events, action=action, signer=who, verifier=verifier, **extra)
        events = sr.append_signed_event_to_ledger(
            events, event, scheme="ed25519", signer_key_ids=keys, signer=signer, verifier=verifier)
    sr.replay(events, verifier=verifier)
    assert all(e.get("profile") == "SATROOT-MACHINE-1" for e in events), "the engine stamps the profile"
    assert sr.validate_instance_against_schema(events) == 4
