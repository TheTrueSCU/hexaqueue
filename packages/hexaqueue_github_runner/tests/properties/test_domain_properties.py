"""Property-based tests for hexaqueue_github_runner domain invariants."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from hexaqueue_github_runner.domain.jit import JitRunnerConfig
from hexaqueue_github_runner.domain.labels import LabelTranslator
from hexaqueue_github_runner.domain.pool import (
    RunnerPoolState,
    WarmPoolConfig,
    WarmPoolRunner,
)
from hexaqueue_github_runner.domain.traceability import JobSummaryAnnotation

_PLATFORM_LABELS = ["self-hosted", "linux", "x64", "arm64", "hexaqueue"]
_KNOWN_GPU_MODELS = ["h100", "a100", "a10g", "l4", "l40", "t4", "v100", "rtx4090"]


@settings(max_examples=80, deadline=None)
@given(labels=st.lists(st.text(max_size=24), max_size=12))
def test_label_translator_always_produces_bounded_requirements(
    labels: list[str],
) -> None:
    """Arbitrary label lists always yield bounded ResourceRequirements."""
    translator = LabelTranslator()
    reqs = translator.translate(labels)
    assert reqs.cpus >= 1
    assert reqs.ram_mb >= 128
    assert reqs.gpus >= 0
    assert reqs.scratch_mb >= 0
    assert reqs.walltime_seconds >= 10


@settings(max_examples=60, deadline=None)
@given(
    subset=st.lists(st.sampled_from(_PLATFORM_LABELS), max_size=8),
)
def test_label_translator_ignores_platform_labels(subset: list[str]) -> None:
    """Platform-only labels leave default resource requirements unchanged."""
    translator = LabelTranslator(
        default_cpus=3,
        default_ram_mb=2048,
        default_scratch_mb=8192,
        default_walltime_seconds=900,
    )
    reqs = translator.translate(subset)
    assert reqs.cpus == 3
    assert reqs.ram_mb == 2048
    assert reqs.scratch_mb == 8192
    assert reqs.walltime_seconds == 900
    assert reqs.gpus == 0
    assert reqs.gpu_model is None


@settings(max_examples=80, deadline=None)
@given(
    cpus=st.integers(min_value=0, max_value=256),
    ram_gb=st.integers(min_value=0, max_value=1024),
    scratch_gb=st.integers(min_value=1, max_value=2048),
    minutes=st.integers(min_value=0, max_value=600),
    gpu_qty=st.integers(min_value=1, max_value=8),
    gpu_model=st.sampled_from(_KNOWN_GPU_MODELS),
    uppercase=st.booleans(),
)
def test_label_translator_explicit_labels_clamp_and_ignore_case(
    cpus: int,
    ram_gb: int,
    scratch_gb: int,
    minutes: int,
    gpu_qty: int,
    gpu_model: str,
    uppercase: bool,
) -> None:
    """Explicit resource labels clamp to safe minimums and are case-insensitive."""
    labels = [
        f"cpu-{cpus}-cores",
        f"ram-{ram_gb}gb",
        f"scratch-{scratch_gb}gb",
        f"walltime-{minutes}m",
        f"{gpu_qty}x-gpu-{gpu_model}",
    ]
    if uppercase:
        labels = [f"  {lbl.upper()}  " for lbl in labels]

    translator = LabelTranslator()
    reqs = translator.translate(labels)
    assert reqs.cpus == max(1, cpus)
    assert reqs.ram_mb == max(128, ram_gb * 1024)
    assert reqs.scratch_mb == scratch_gb * 1024
    assert reqs.walltime_seconds == max(10, minutes * 60)
    assert reqs.gpus == gpu_qty
    assert reqs.gpu_model == gpu_model


@settings(max_examples=60, deadline=None)
@given(
    job_id=st.text(min_size=1, max_size=24),
    run_id=st.text(min_size=1, max_size=24),
    workflow_job_id=st.integers(min_value=1, max_value=10_000_000),
    exec_seconds=st.floats(
        min_value=0.0, max_value=86400.0, allow_nan=False, allow_infinity=False
    ),
    credit_burn=st.floats(
        min_value=0.0, max_value=1000.0, allow_nan=False, allow_infinity=False
    ),
    cost_usd=st.floats(
        min_value=0.0, max_value=500.0, allow_nan=False, allow_infinity=False
    ),
    is_free_tier=st.booleans(),
    gpu_model=st.one_of(st.none(), st.sampled_from(_KNOWN_GPU_MODELS)),
    node_id=st.one_of(st.none(), st.text(min_size=1, max_size=16)),
    provider=st.one_of(st.none(), st.sampled_from(["OCI", "GCP", "AWS"])),
)
def test_job_summary_annotation_markdown_invariants(
    job_id: str,
    run_id: str,
    workflow_job_id: int,
    exec_seconds: float,
    credit_burn: float,
    cost_usd: float,
    is_free_tier: bool,
    gpu_model: str | None,
    node_id: str | None,
    provider: str | None,
) -> None:
    """Markdown summaries preserve core IDs and toggle optional sections faithfully."""
    ann = JobSummaryAnnotation(
        job_id=job_id,
        run_id=run_id,
        workflow_job_id=workflow_job_id,
        execution_seconds=exec_seconds,
        credit_burn=credit_burn,
        cost_usd=cost_usd,
        is_free_tier=is_free_tier,
        gpu_model=gpu_model,
        node_id=node_id,
        provider=provider,
    )
    md = ann.to_markdown_summary()
    assert f"`{job_id}`" in md
    assert f"`{run_id}`" in md
    assert f"`{exec_seconds:.2f}s`" in md
    assert f"`{credit_burn:.4f} HQ`" in md
    assert ("Verified $0.00 Free Tier" in md) is is_free_tier
    assert ("**GPU Model**:" in md) is (gpu_model is not None)
    assert ("**Cluster Node**:" in md) is (node_id is not None)
    assert ("**Cloud Provider**:" in md) is (provider is not None)


@settings(max_examples=50, deadline=None)
@given(
    runner_id=st.integers(min_value=1, max_value=10_000_000),
    runner_name=st.text(min_size=1, max_size=24),
    encoded=st.text(min_size=1, max_size=48),
    labels=st.lists(st.text(min_size=1, max_size=12), max_size=5),
    state=st.sampled_from(list(RunnerPoolState)),
    min_idle=st.integers(min_value=0, max_value=50),
    max_capacity=st.integers(min_value=1, max_value=100),
)
def test_runner_domain_models_json_roundtrip(
    runner_id: int,
    runner_name: str,
    encoded: str,
    labels: list[str],
    state: RunnerPoolState,
    min_idle: int,
    max_capacity: int,
) -> None:
    """Pydantic domain models round-trip losslessly through JSON."""
    jit = JitRunnerConfig(
        runner_id=runner_id,
        runner_name=runner_name,
        encoded_jit_config=encoded,
        labels=labels,
    )
    assert JitRunnerConfig.model_validate_json(jit.model_dump_json()) == jit

    cfg = WarmPoolConfig(
        pool_id="pool-a",
        labels=labels,
        min_idle=min_idle,
        max_capacity=max_capacity,
    )
    assert WarmPoolConfig.model_validate_json(cfg.model_dump_json()) == cfg

    member = WarmPoolRunner(
        runner_id=runner_id,
        runner_name=runner_name,
        pool_id="pool-a",
        state=state,
    )
    assert WarmPoolRunner.model_validate_json(member.model_dump_json()) == member
