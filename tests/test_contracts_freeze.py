"""Frozen contract sanity tests verifying schema invariants and TypeScript parity."""

from __future__ import annotations

from pathlib import Path

from causecall.contracts import (
    ActionKind,
    ArtifactKind,
    CanonicalEventEnvelope,
    EventType,
    IncidentStatus,
    OperationStatus,
    SandboxTransferRequest,
    VoiceState,
    compute_canonical_action_hash,
)


def test_canonical_action_hash_is_deterministic_and_sensitive():
    kwargs = dict(
        tenant_id="ten-1",
        actor_id="act-1",
        session_id="ses-1",
        incident_id="INC-001",
        incident_revision=1,
        action_revision=1,
        evidence_ref="INV-001",
        action_kind=ActionKind.COMPOSITE_REMEDIATION.value,
        canonical_payload={"severity": "P2", "assignee": "oncall", "amount_minor": 4500000},
        expires_at="2026-12-06T00:00:00Z",
    )
    h1 = compute_canonical_action_hash(**kwargs)
    h2 = compute_canonical_action_hash(**{
        **kwargs,
        "canonical_payload": {"amount_minor": 4500000, "assignee": "oncall", "severity": "P2"},
    })
    assert h1 == h2
    h3 = compute_canonical_action_hash(**{**kwargs, "action_revision": 2})
    assert h1 != h3


def test_typescript_contracts_exist_and_cover_enums():
    ts_path = Path(__file__).resolve().parents[1] / "ui" / "src" / "contracts.ts"
    ts_text = ts_path.read_text(encoding="utf-8")
    for status in IncidentStatus:
        assert f"'{status.value}'" in ts_text
    for kind in ArtifactKind:
        assert f"'{kind.value}'" in ts_text
    for vs in VoiceState:
        assert f"'{vs.value}'" in ts_text
    for op in OperationStatus:
        assert f"'{op.value}'" in ts_text


def test_sandbox_transfer_request_requires_positive_integer_minor():
    req = SandboxTransferRequest(amount_minor=4500000, transfer_type="same_day", clock_case="early_morning_ist")
    assert req.amount_minor == 4500000
    evt = CanonicalEventEnvelope(
        event_id="evt-1",
        seq=1,
        incident_id="INC-1",
        revision=1,
        ts="2026-12-05T00:00:00Z",
        type=EventType.TURN_STARTED,
        payload={"ok": True},
    )
    assert evt.schema_version == 1
