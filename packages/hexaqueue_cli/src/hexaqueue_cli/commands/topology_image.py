"""CLI commands for listing, promoting, and rolling back worker golden images (#504).

Notes/Architectural Intent:
    Implements ``hq topology image {list,promote,rollback}`` over
    ``ImagePointerCatalog`` and ``ImageRegistryPort``. Automated CI builds only
    produce ``candidate`` images; promotion and rollback are explicit,
    manual-only operations that rotate ``active -> previous`` in
    ``deploy/topologies/worker-images.yaml`` and optionally update cloud labels.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
import yaml
from rich.console import Console
from rich.table import Table

from hexaqueue_core.adapters.images import (
    GcpImageRegistryAdapter,
    OciImageRegistryAdapter,
)
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageArch,
    ImageLifecycleState,
    ImagePointerCatalog,
    WorkerImageRecord,
    make_pointer_key,
)
from hexaqueue_core.ports.images import ImageRegistryPort

app = typer.Typer(
    name="image",
    help="List, promote, and roll back pinned worker golden images.",
    no_args_is_help=True,
)
console = Console()
DEFAULT_POINTER_FILE = Path("deploy/topologies/worker-images.yaml")


def _load_catalog(path: Path) -> ImagePointerCatalog:
    """Load and validate an ``ImagePointerCatalog`` YAML file."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        console.print(f"[red]Error:[/red] Pointer file '{path}' must be a mapping.")
        raise typer.Exit(code=1)
    return ImagePointerCatalog.model_validate(raw)


def _save_catalog(path: Path, catalog: ImagePointerCatalog) -> None:
    """Atomically persist an ``ImagePointerCatalog`` YAML file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.tmp")
    tmp_path.write_text(
        yaml.safe_dump(catalog.model_dump(mode="json"), sort_keys=False),
        encoding="utf-8",
    )
    tmp_path.replace(path)


def _resolve_registry(
    csp: CspProvider,
    project_id: str | None,
    *,
    compartment_id: str | None = None,
    region: str = "us-phoenix-1",
) -> ImageRegistryPort:
    """Instantiate the cloud registry adapter for ``csp``."""
    if csp == CspProvider.GCP:
        if not project_id:
            console.print(
                "[red]Error:[/red] --project-id is required for GCP registry access."
            )
            raise typer.Exit(code=1)
        return GcpImageRegistryAdapter(project_id)
    if csp == CspProvider.OCI:
        if not compartment_id:
            console.print(
                "[red]Error:[/red] --compartment-id is required for OCI registry access."
            )
            raise typer.Exit(code=1)
        return OciImageRegistryAdapter(compartment_id, region=region)
    console.print(
        f"[red]Error:[/red] Registry adapter for '{csp.value}' is not implemented yet."
    )
    raise typer.Exit(code=1)


def _effective_state(
    record: WorkerImageRecord,
    active_id: str | None,
    previous_id: str | None,
) -> str:
    """Compute effective pin-aware state label for display."""
    if record.image_id == active_id:
        return ImageLifecycleState.ACTIVE.value
    if record.image_id == previous_id:
        return ImageLifecycleState.PREVIOUS.value
    return record.state.value


@app.command("list")
def list_cmd(
    csp: Annotated[
        str, typer.Option("--csp", help="Cloud provider (e.g. gcp).")
    ] = "gcp",
    region: Annotated[str, typer.Option("--region", help="Cloud region.")] = "us-west4",
    role: Annotated[str, typer.Option("--role", help="Image role.")] = "worker",
    arch: Annotated[
        str, typer.Option("--arch", help="CPU architecture (amd64|arm64).")
    ] = "amd64",
    pool: Annotated[
        str | None,
        typer.Option("--pool", help="Optional pool override name (e.g. a4)."),
    ] = None,
    project_id: Annotated[
        str | None,
        typer.Option(
            "--project-id",
            envvar="GCP_PROJECT_ID",
            help="GCP project ID for querying live custom images.",
        ),
    ] = None,
    compartment_id: Annotated[
        str | None,
        typer.Option(
            "--compartment-id",
            envvar="OCI_COMPARTMENT_OCID",
            help="OCI compartment OCID for querying live custom images.",
        ),
    ] = None,
    pointer_file: Annotated[
        Path,
        typer.Option("--pointer-file", help="Path to worker-images.yaml catalog."),
    ] = DEFAULT_POINTER_FILE,
) -> None:
    """List pinned active/previous pointers and optional live cloud images.

    Args:
        csp: Cloud provider name.
        region: Cloud region storing images.
        role: Image role filter.
        arch: CPU architecture filter.
        pool: Optional pool override name (e.g. ``"a4"``).
        project_id: Optional GCP project ID to query live candidates.
        compartment_id: Optional OCI compartment OCID to query live candidates.
        pointer_file: Path to the authoritative pointer YAML file.

    Raises:
        typer.Exit: On invalid provider/arch or missing pointer file.
    """
    provider = CspProvider(csp.upper())
    arch_enum = ImageArch(arch.lower())
    catalog = _load_catalog(pointer_file)
    key = make_pointer_key(provider, region, role, arch_enum, pool=pool)
    pointer = catalog.resolve_pointer(provider, region, role, arch_enum, pool=pool)

    console.print(
        f"[bold]Slot:[/bold] {key}  "
        f"[green]active=[/green]{pointer.active_image_id or 'none'}  "
        f"[yellow]previous=[/yellow]{pointer.previous_image_id or 'none'}"
    )
    if not project_id and not compartment_id:
        return

    registry = _resolve_registry(
        provider,
        project_id,
        compartment_id=compartment_id,
        region=region,
    )
    records = registry.list_images(role=role)
    table = Table(title=f"Worker Golden Images ({key})")
    table.add_column("Image ID", style="cyan")
    table.add_column("State")
    table.add_column("Trigger")
    table.add_column("Git SHA")
    table.add_column("Trivy")
    table.add_column("Build Date")
    for rec in records:
        state_lbl = _effective_state(
            rec, pointer.active_image_id, pointer.previous_image_id
        )
        trivy_txt = f"{rec.trivy_status} (c={rec.trivy_critical}, h={rec.trivy_high})"
        table.add_row(
            rec.image_id,
            state_lbl,
            rec.trigger.value,
            rec.git_sha,
            trivy_txt,
            rec.build_date,
        )
    console.print(table)


@app.command("promote")
def promote_cmd(
    image: Annotated[str, typer.Option("--image", help="Image ID to promote.")],
    actor: Annotated[
        str, typer.Option("--actor", help="Admin identifier for audit trail.")
    ],
    csp: Annotated[
        str, typer.Option("--csp", help="Cloud provider (e.g. gcp).")
    ] = "gcp",
    region: Annotated[str, typer.Option("--region", help="Cloud region.")] = "us-west4",
    role: Annotated[str, typer.Option("--role", help="Image role.")] = "worker",
    arch: Annotated[
        str, typer.Option("--arch", help="CPU architecture (amd64|arm64).")
    ] = "amd64",
    pool: Annotated[
        str | None,
        typer.Option("--pool", help="Optional pool override name (e.g. a4)."),
    ] = None,
    project_id: Annotated[
        str | None,
        typer.Option(
            "--project-id",
            envvar="GCP_PROJECT_ID",
            help="GCP project ID (required with --apply-labels for GCP).",
        ),
    ] = None,
    compartment_id: Annotated[
        str | None,
        typer.Option(
            "--compartment-id",
            envvar="OCI_COMPARTMENT_OCID",
            help="OCI compartment OCID (required with --apply-labels for OCI).",
        ),
    ] = None,
    apply_labels: Annotated[
        bool,
        typer.Option(
            "--apply-labels",
            help="Also rotate hq-state labels on cloud images.",
        ),
    ] = False,
    pointer_file: Annotated[
        Path,
        typer.Option("--pointer-file", help="Path to worker-images.yaml catalog."),
    ] = DEFAULT_POINTER_FILE,
) -> None:
    """Promote a candidate image to active and rotate prior active to previous.

    Args:
        image: Candidate or rollback image ID to promote.
        actor: Admin identity performing the promotion.
        csp: Cloud provider name.
        region: Cloud region storing the image.
        role: Image role.
        arch: CPU architecture.
        pool: Optional pool override name (e.g. ``"a4"``).
        project_id: GCP project ID when verifying or updating cloud labels.
        compartment_id: OCI compartment OCID when verifying/updating OCI tags.
        apply_labels: When True, update ``hq-state`` labels in the cloud store.
        pointer_file: Path to the authoritative pointer YAML file.

    Raises:
        typer.Exit: If promotion validation fails.
    """
    provider = CspProvider(csp.upper())
    arch_enum = ImageArch(arch.lower())
    catalog = _load_catalog(pointer_file)
    key = make_pointer_key(provider, region, role, arch_enum, pool=pool)
    prior_pointer = catalog.get_pointer(key)

    registry: ImageRegistryPort | None = None
    if apply_labels or project_id or compartment_id:
        registry = _resolve_registry(
            provider,
            project_id,
            compartment_id=compartment_id,
            region=region,
        )
        records = {r.image_id: r for r in registry.list_images(role=role)}
        target = records.get(image)
        if target is None:
            console.print(
                f"[red]Error:[/red] Image '{image}' not found in {provider.value}."
            )
            raise typer.Exit(code=1)
        if not target.is_promotable:
            console.print(
                f"[red]Error:[/red] Image '{image}' is not promotable "
                f"(state={target.state.value}, trivy={target.trivy_status}, "
                f"critical={target.trivy_critical})."
            )
            raise typer.Exit(code=1)

    try:
        updated = catalog.promote(key, image_id=image, actor=actor)
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    _save_catalog(pointer_file, updated)
    if apply_labels and registry is not None:
        registry.set_image_state(image, ImageLifecycleState.ACTIVE)
        if prior_pointer.active_image_id:
            registry.set_image_state(
                prior_pointer.active_image_id, ImageLifecycleState.PREVIOUS
            )

    new_ptr = updated.get_pointer(key)
    console.print(
        f"[green]Promoted[/green] {key}: active={new_ptr.active_image_id}, "
        f"previous={new_ptr.previous_image_id or 'none'} (by {actor})"
    )


@app.command("rollback")
def rollback_cmd(
    actor: Annotated[
        str, typer.Option("--actor", help="Admin identifier for audit trail.")
    ],
    csp: Annotated[
        str, typer.Option("--csp", help="Cloud provider (e.g. gcp).")
    ] = "gcp",
    region: Annotated[str, typer.Option("--region", help="Cloud region.")] = "us-west4",
    role: Annotated[str, typer.Option("--role", help="Image role.")] = "worker",
    arch: Annotated[
        str, typer.Option("--arch", help="CPU architecture (amd64|arm64).")
    ] = "amd64",
    pool: Annotated[
        str | None,
        typer.Option("--pool", help="Optional pool override name (e.g. a4)."),
    ] = None,
    project_id: Annotated[
        str | None,
        typer.Option(
            "--project-id",
            envvar="GCP_PROJECT_ID",
            help="GCP project ID (required with --apply-labels for GCP).",
        ),
    ] = None,
    compartment_id: Annotated[
        str | None,
        typer.Option(
            "--compartment-id",
            envvar="OCI_COMPARTMENT_OCID",
            help="OCI compartment OCID (required with --apply-labels for OCI).",
        ),
    ] = None,
    apply_labels: Annotated[
        bool,
        typer.Option(
            "--apply-labels",
            help="Also swap hq-state labels on cloud images.",
        ),
    ] = False,
    pointer_file: Annotated[
        Path,
        typer.Option("--pointer-file", help="Path to worker-images.yaml catalog."),
    ] = DEFAULT_POINTER_FILE,
) -> None:
    """Swap the active image pointer back to ``previous_image_id``.

    Args:
        actor: Admin identity performing the rollback.
        csp: Cloud provider name.
        region: Cloud region storing the image.
        role: Image role.
        arch: CPU architecture.
        pool: Optional pool override name (e.g. ``"a4"``).
        project_id: GCP project ID when updating cloud labels.
        compartment_id: OCI compartment OCID when updating OCI tags.
        apply_labels: When True, swap ``hq-state`` labels in the cloud store.
        pointer_file: Path to the authoritative pointer YAML file.

    Raises:
        typer.Exit: If rollback validation fails.
    """
    provider = CspProvider(csp.upper())
    arch_enum = ImageArch(arch.lower())
    catalog = _load_catalog(pointer_file)
    key = make_pointer_key(provider, region, role, arch_enum, pool=pool)
    prior_pointer = catalog.get_pointer(key)

    try:
        updated = catalog.rollback(key, actor=actor)
    except ValueError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    new_ptr = updated.get_pointer(key)
    if apply_labels:
        registry = _resolve_registry(
            provider,
            project_id,
            compartment_id=compartment_id,
            region=region,
        )
        if new_ptr.active_image_id:
            registry.set_image_state(
                new_ptr.active_image_id, ImageLifecycleState.ACTIVE
            )
        if prior_pointer.active_image_id:
            registry.set_image_state(
                prior_pointer.active_image_id, ImageLifecycleState.PREVIOUS
            )

    _save_catalog(pointer_file, updated)
    console.print(
        f"[yellow]Rolled back[/yellow] {key}: active={new_ptr.active_image_id}, "
        f"previous={new_ptr.previous_image_id or 'none'} (by {actor})"
    )


__all__ = [
    "app",
    "list_cmd",
    "promote_cmd",
    "rollback_cmd",
]
