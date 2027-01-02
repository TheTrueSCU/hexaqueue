"""Unit tests for hexaqueue_cli.commands.topology."""

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from hexaqueue_cli.main import app

runner = CliRunner()


def _write_yaml(path: Path, data: dict) -> Path:
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _base_manifest() -> dict:
    return {
        "name": "poc-oci",
        "nodes": [
            {
                "id": "oci-ctrl",
                "kind": "controller",
                "provider": "OCI",
                "region": "us-phoenix-1",
                "label": "OCI Controller",
            },
            {
                "id": "oci-adb",
                "kind": "database",
                "provider": "OCI",
                "region": "us-phoenix-1",
                "label": "Oracle ADB",
            },
        ],
        "edges": [
            {
                "source": "oci-ctrl",
                "target": "oci-adb",
                "transport": "private_vcn",
            }
        ],
    }


def _target_manifest() -> dict:
    base = _base_manifest()
    return {
        **base,
        "name": "poc-oci-gcp",
        "nodes": [
            *base["nodes"],
            {
                "id": "gcp-pool",
                "kind": "worker_pool",
                "provider": "GCP",
                "region": "us-west4",
                "zone": "us-west4-a",
                "label": "GCP Spillover",
                "pool_size": 0,
                "min_nodes": 0,
                "max_nodes": 2,
                "machine_type": "e2-standard-4",
                "spot": True,
                "transport": "tailscale",
            },
        ],
        "edges": [
            *base["edges"],
            {
                "source": "oci-ctrl",
                "target": "gcp-pool",
                "transport": "tailscale",
                "label": "tailscale",
            },
        ],
    }


def test_stack_plan_validates_and_emits_artifacts(tmp_path: Path) -> None:
    base_path = _write_yaml(tmp_path / "base.yaml", _base_manifest())
    target_path = _write_yaml(tmp_path / "target.yaml", _target_manifest())
    tfvars_json = tmp_path / "gcp.tfvars.json"
    tfvars_hcl = tmp_path / "gcp.tfvars"
    svg_path = tmp_path / "plan.svg"
    mermaid_path = tmp_path / "plan.mmd"

    result = runner.invoke(
        app,
        [
            "topology",
            "plan",
            str(target_path),
            "--diff",
            str(base_path),
            "--provider",
            "GCP",
            "--tfvars-out",
            str(tfvars_json),
            "--diagram",
            str(svg_path),
            "--mermaid-out",
            str(mermaid_path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    parsed = json.loads(result.output)
    assert parsed["valid"] is True
    assert parsed["providers"] == ["GCP", "OCI"]
    assert parsed["diff"] is not None

    tfvars_data = json.loads(tfvars_json.read_text(encoding="utf-8"))
    assert tfvars_data["region"] == "us-west4"
    assert tfvars_data["zone"] == "us-west4-a"
    assert tfvars_data["spot"] is True

    svg_text = svg_path.read_text(encoding="utf-8")
    assert "<svg" in svg_text
    assert 'role="img"' in svg_text
    assert "GCP Spillover (worker_pool) [+]" in svg_text

    mermaid_text = mermaid_path.read_text(encoding="utf-8")
    assert "flowchart LR" in mermaid_text
    assert "class gcp_pool added;" in mermaid_text

    hcl_result = runner.invoke(
        app,
        [
            "topology",
            "plan",
            str(target_path),
            "--provider",
            "GCP",
            "--tfvars-out",
            str(tfvars_hcl),
        ],
    )
    assert hcl_result.exit_code == 0, hcl_result.output
    assert 'region = "us-west4"' in tfvars_hcl.read_text(encoding="utf-8")


def test_stack_plan_rejects_invalid_manifest(tmp_path: Path) -> None:
    bad_path = _write_yaml(tmp_path / "bad.yaml", {"name": "empty", "nodes": []})
    result = runner.invoke(app, ["topology", "plan", str(bad_path)])
    assert result.exit_code == 1
    assert "Validation error" in result.output


def test_stack_plan_rejects_non_mapping_manifest(tmp_path: Path) -> None:
    bad_path = tmp_path / "list.yaml"
    bad_path.write_text("- item1\n- item2\n", encoding="utf-8")
    result = runner.invoke(app, ["topology", "plan", str(bad_path)])
    assert result.exit_code == 1
    assert "mapping" in result.output


def test_stack_plan_supports_live_comparison_and_redact(tmp_path: Path) -> None:
    base_path = _write_yaml(tmp_path / "base.yaml", _base_manifest())
    target_path = _write_yaml(tmp_path / "target.yaml", _target_manifest())
    live_path = _write_yaml(
        tmp_path / "live.yaml",
        {
            "name": "live",
            "nodes": [
                {
                    "id": "oci-ctrl",
                    "kind": "controller",
                    "provider": "OCI",
                    "label": "OCI Controller",
                },
                {
                    "id": "gcp-w1",
                    "kind": "worker_pool",
                    "provider": "GCP",
                    "label": "gcp-worker-secret-1",
                },
            ],
        },
    )
    mermaid_path = tmp_path / "redacted.mmd"

    result = runner.invoke(
        app,
        [
            "topology",
            "plan",
            str(target_path),
            "--diff",
            str(base_path),
            "--live",
            str(live_path),
            "--redact",
            "--mermaid-out",
            str(mermaid_path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == 0, result.output
    parsed = json.loads(result.output)
    assert parsed["redacted"] is True
    assert parsed["comparison"] is not None
    assert parsed["comparison"]["deployed_drift"]["pools"][0]["status"] == (
        "undeclared_provider"
    )
    mermaid_text = mermaid_path.read_text(encoding="utf-8")
    assert "us-west4" not in mermaid_text
    assert "GCP Spillover" not in mermaid_text
    assert "Controller" in mermaid_text


def test_stack_plan_table_diff_and_live_drift(tmp_path: Path) -> None:
    """Verify table output covers diff summary, deployed drift, and apply impact tables."""
    base_path = _write_yaml(tmp_path / "base.yaml", _base_manifest())
    target_path = _write_yaml(tmp_path / "target.yaml", _target_manifest())
    live_path = _write_yaml(tmp_path / "live.yaml", _base_manifest())

    diff_live_res = runner.invoke(
        app,
        [
            "topology",
            "plan",
            str(target_path),
            "--diff",
            str(base_path),
            "--live",
            str(live_path),
        ],
    )
    assert diff_live_res.exit_code == 0, diff_live_res.output
    assert "Summary:" in diff_live_res.output
    assert "Deployed Drift" in diff_live_res.output
    assert "Apply Impact" in diff_live_res.output

    live_only_res = runner.invoke(
        app,
        [
            "topology",
            "plan",
            str(target_path),
            "--live",
            str(live_path),
        ],
    )
    assert live_only_res.exit_code == 0, live_only_res.output
    assert "Apply Impact" in live_only_res.output


def test_stack_plan_diagram_mmd_and_png_fallback(tmp_path: Path, monkeypatch) -> None:
    """Verify .mmd diagram output and clean exit when PNG renderer is unavailable."""
    target_path = _write_yaml(tmp_path / "target.yaml", _target_manifest())
    mmd_path = tmp_path / "out.mmd"
    mmd_res = runner.invoke(
        app,
        ["topology", "plan", str(target_path), "--diagram", str(mmd_path)],
    )
    assert mmd_res.exit_code == 0, mmd_res.output
    assert "flowchart LR" in mmd_path.read_text(encoding="utf-8")

    monkeypatch.setattr(
        "hexaqueue_cli.commands.topology.render_topology_diagram",
        lambda *_a, **_kw: None,
    )
    png_path = tmp_path / "out.png"
    png_res = runner.invoke(
        app,
        ["topology", "plan", str(target_path), "--diagram", str(png_path)],
    )
    assert png_res.exit_code == 1
    assert "PNG rendering requires" in png_res.output
