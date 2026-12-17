"""Unit tests for suite domain models."""

from hexaqueue_core.domain.suite.models import SuiteSpec, TaskSpec


def test_suite_spec_defaults() -> None:
    """Verify SuiteSpec constructs with minimal task."""
    spec = SuiteSpec(id="s1", tasks=[TaskSpec(id="t1", command="echo ok")])
    assert spec.id == "s1"
