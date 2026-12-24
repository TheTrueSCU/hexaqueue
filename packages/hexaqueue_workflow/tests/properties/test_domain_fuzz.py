"""Property-based invariant fuzzing tests for hexaqueue_workflow domain models.

Notes/Architectural Intent:
    Exercises envelope round-trips, validation guards, immutability, and JSON
    serialization across randomized inputs for artifact references, step mappings,
    distributed workflow configs, barrier models, and infra provisioning specs.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from hexaqueue_workflow.domain.barrier import (
    BarrierPartition,
    BarrierResolutionSummary,
    BarrierState,
)
from hexaqueue_workflow.domain.models import (
    ArtifactReference,
    DistributedWorkflowConfig,
    WorkflowStepJobMapping,
)
from hexaqueue_workflow.domain.provisioner import InfraPlanSpec, InfraProvisionResult

_NON_BLANK_TEXT = st.text(min_size=1, max_size=64).filter(lambda s: s.strip() != "")
_BLANK_TEXT = st.text(alphabet=" \t\n\r", max_size=16)
_AWARE_UTC_DATETIMES = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.just(UTC),
)


@given(
    storage_uri=_NON_BLANK_TEXT,
    size_bytes=st.integers(min_value=0, max_value=10**12),
    content_hash=st.one_of(st.none(), st.text(min_size=1, max_size=64)),
    mime_type=st.text(min_size=1, max_size=64),
    staged_at=_AWARE_UTC_DATETIMES,
)
def test_artifact_reference_envelope_round_trip(
    storage_uri: str,
    size_bytes: int,
    content_hash: str | None,
    mime_type: str,
    staged_at: datetime,
) -> None:
    """ArtifactReference round-trips losslessly through its serializable envelope."""
    ref = ArtifactReference(
        storage_uri=storage_uri,
        size_bytes=size_bytes,
        content_hash=content_hash,
        mime_type=mime_type,
        staged_at=staged_at,
    )
    envelope = ref.to_envelope()
    assert ArtifactReference.is_artifact_envelope(envelope) is True

    restored = ArtifactReference.from_envelope(envelope)
    assert restored == ref


@given(
    payload=st.one_of(
        st.none(),
        st.booleans(),
        st.integers(),
        st.text(max_size=32),
        st.lists(st.integers(), max_size=5),
        st.dictionaries(
            keys=st.text(max_size=16).filter(lambda k: k != "$artifact_ref"),
            values=st.integers(),
            max_size=4,
        ),
    )
)
def test_is_artifact_envelope_rejects_non_envelopes(payload: object) -> None:
    """Arbitrary values without $artifact_ref=True are never treated as envelopes."""
    result = ArtifactReference.is_artifact_envelope(payload)
    assert result is False


@given(storage_uri=_BLANK_TEXT, size_bytes=st.integers(min_value=0, max_value=1024))
def test_artifact_reference_rejects_blank_uri(
    storage_uri: str, size_bytes: int
) -> None:
    """Blank or whitespace-only storage URIs are always rejected."""
    with pytest.raises(ValidationError):
        ArtifactReference(storage_uri=storage_uri, size_bytes=size_bytes)


@given(size_bytes=st.integers(min_value=-1024, max_value=-1))
def test_artifact_reference_rejects_negative_size(size_bytes: int) -> None:
    """Negative artifact byte sizes are always rejected."""
    with pytest.raises(ValidationError):
        ArtifactReference(storage_uri="s3://bucket/key", size_bytes=size_bytes)


@given(
    step_name=_NON_BLANK_TEXT,
    cpu_cores=st.floats(
        min_value=0.1, max_value=256.0, allow_nan=False, allow_infinity=False
    ),
    memory_mb=st.integers(min_value=16, max_value=1_048_576),
    gpu_count=st.integers(min_value=0, max_value=64),
    tags=st.lists(st.text(max_size=16), max_size=5),
    args=st.lists(st.text(max_size=16), max_size=5),
    env=st.dictionaries(
        st.text(min_size=1, max_size=12), st.text(max_size=16), max_size=4
    ),
)
def test_workflow_step_job_mapping_json_round_trip(
    step_name: str,
    cpu_cores: float,
    memory_mb: int,
    gpu_count: int,
    tags: list[str],
    args: list[str],
    env: dict[str, str],
) -> None:
    """WorkflowStepJobMapping round-trips through JSON and preserves field invariants."""
    mapping = WorkflowStepJobMapping(
        step_name=step_name,
        cpu_cores=cpu_cores,
        memory_mb=memory_mb,
        gpu_count=gpu_count,
        tags=tags,
        args=args,
        env=env,
    )
    restored = WorkflowStepJobMapping.model_validate_json(mapping.model_dump_json())
    assert restored == mapping


@given(step_name=_BLANK_TEXT)
def test_workflow_step_job_mapping_rejects_blank_name(step_name: str) -> None:
    """Blank or whitespace-only step names are always rejected."""
    with pytest.raises(ValidationError):
        WorkflowStepJobMapping(step_name=step_name)


@given(
    artifact_threshold_bytes=st.integers(min_value=1, max_value=10**9),
    default_cpu_cores=st.floats(
        min_value=0.1, max_value=128.0, allow_nan=False, allow_infinity=False
    ),
    default_memory_mb=st.integers(min_value=16, max_value=512_000),
    default_gpu_count=st.integers(min_value=0, max_value=32),
    poll_interval_seconds=st.floats(
        min_value=0.001, max_value=60.0, allow_nan=False, allow_infinity=False
    ),
    timeout_seconds=st.floats(
        min_value=1.0, max_value=86_400.0, allow_nan=False, allow_infinity=False
    ),
    storage_prefix=st.text(max_size=32),
)
def test_distributed_workflow_config_json_round_trip(
    artifact_threshold_bytes: int,
    default_cpu_cores: float,
    default_memory_mb: int,
    default_gpu_count: int,
    poll_interval_seconds: float,
    timeout_seconds: float,
    storage_prefix: str,
) -> None:
    """DistributedWorkflowConfig round-trips through JSON with valid bounds."""
    cfg = DistributedWorkflowConfig(
        artifact_threshold_bytes=artifact_threshold_bytes,
        default_cpu_cores=default_cpu_cores,
        default_memory_mb=default_memory_mb,
        default_gpu_count=default_gpu_count,
        poll_interval_seconds=poll_interval_seconds,
        timeout_seconds=timeout_seconds,
        storage_prefix=storage_prefix,
    )
    restored = DistributedWorkflowConfig.model_validate_json(cfg.model_dump_json())
    assert restored == cfg


@given(
    partition_id=st.integers(min_value=0, max_value=10_000),
    sub_step_name=_NON_BLANK_TEXT,
    node_id=_NON_BLANK_TEXT,
    status=_NON_BLANK_TEXT,
    error=st.one_of(st.none(), st.text(max_size=64)),
)
def test_barrier_partition_json_round_trip_and_immutability(
    partition_id: int,
    sub_step_name: str,
    node_id: str,
    status: str,
    error: str | None,
) -> None:
    """BarrierPartition is immutable and round-trips cleanly through JSON."""
    part = BarrierPartition(
        partition_id=partition_id,
        sub_step_name=sub_step_name,
        node_id=node_id,
        status=status,
        error=error,
    )
    restored = BarrierPartition.model_validate_json(part.model_dump_json())
    assert restored == part
    with pytest.raises(ValidationError):
        part.status = "MUTATED"  # ty: ignore[invalid-assignment]


@given(
    step_name=_NON_BLANK_TEXT,
    total_partitions=st.integers(min_value=0, max_value=1000),
    completed_partitions=st.integers(min_value=0, max_value=1000),
    failed_partitions=st.integers(min_value=0, max_value=1000),
    state=st.sampled_from(list(BarrierState)),
    duration_seconds=st.floats(
        min_value=0.0, max_value=86_400.0, allow_nan=False, allow_infinity=False
    ),
)
def test_barrier_resolution_summary_json_round_trip(
    step_name: str,
    total_partitions: int,
    completed_partitions: int,
    failed_partitions: int,
    state: BarrierState,
    duration_seconds: float,
) -> None:
    """BarrierResolutionSummary preserves all BarrierState members across JSON."""
    summary = BarrierResolutionSummary(
        step_name=step_name,
        total_partitions=total_partitions,
        completed_partitions=completed_partitions,
        failed_partitions=failed_partitions,
        state=state,
        duration_seconds=duration_seconds,
    )
    restored = BarrierResolutionSummary.model_validate_json(summary.model_dump_json())
    assert restored == summary


@given(
    plan_path=_NON_BLANK_TEXT,
    timeout_seconds=st.integers(min_value=1, max_value=86_400),
    env=st.dictionaries(
        st.text(min_size=1, max_size=12), st.text(max_size=16), max_size=4
    ),
    success=st.booleans(),
    duration_seconds=st.floats(
        min_value=0.0, max_value=86_400.0, allow_nan=False, allow_infinity=False
    ),
    error_message=st.one_of(st.none(), st.text(max_size=64)),
)
def test_infra_spec_and_result_json_round_trip(
    plan_path: str,
    timeout_seconds: int,
    env: dict[str, str],
    success: bool,
    duration_seconds: float,
    error_message: str | None,
) -> None:
    """InfraPlanSpec and InfraProvisionResult round-trip cleanly through JSON."""
    spec = InfraPlanSpec(plan_path=plan_path, timeout_seconds=timeout_seconds, env=env)
    assert InfraPlanSpec.model_validate_json(spec.model_dump_json()) == spec

    res = InfraProvisionResult(
        success=success,
        duration_seconds=duration_seconds,
        error_message=error_message,
    )
    assert InfraProvisionResult.model_validate_json(res.model_dump_json()) == res
