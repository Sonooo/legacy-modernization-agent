"""Conformance tests for P19 database and language adapters."""

from __future__ import annotations

from pathlib import Path

from core.adapters import (
    DATABASE_ADAPTERS,
    LANGUAGE_ADAPTERS,
    SqlServerAdapter,
    run_database_conformance,
)

FIXTURES = Path(__file__).parent / "conformance/adapter_conformance.json"


def test_all_database_adapters_pass_identical_conformance_suite():
    for name, adapter in DATABASE_ADAPTERS.items():
        result = run_database_conformance(adapter, FIXTURES)
        assert result["failed"] == [], f"{name} failed: {result['failed']}"
        assert result["advertised_ready"] is True
        assert result["diagnostics"], f"{name} must emit unsupported-type diagnostics"
        assert set(result["passed"]) == {
            "precision", "unicode", "timezone", "composite_keys",
            "cycles", "invalid_data", "unsupported_diagnostics",
        }


def test_low_confidence_adapter_is_not_advertised_ready():
    class DraftAdapter(SqlServerAdapter):
        confidence = 0.5

    result = run_database_conformance(DraftAdapter(), FIXTURES, min_confidence=0.8)
    assert result["failed"] == []
    assert result["advertised_ready"] is False


def test_java_and_dotnet_separate_analysis_from_generation():
    java = LANGUAGE_ADAPTERS["java"].analyze(
        '@GetMapping("/orders")\npublic class OrderController { if (a) {} }\nClass.forName("X");',
        "OrderController.java",
    )
    assert java["classes"] == ["OrderController"]
    assert java["endpoints"] == ["/orders"]
    assert java["capabilities"]["analysis"]["supported"] is True
    assert java["capabilities"]["generation"]["supported"] is False
    assert java["capabilities"]["generation"]["confidence"] == 0.0
    assert java["diagnostics"]

    dotnet = LANGUAGE_ADAPTERS["dotnet"].analyze(
        '[HttpPost("/pay")]\npublic class PayController { dynamic x = 1; if (x) {} }',
        "PayController.cs",
    )
    assert dotnet["classes"] == ["PayController"]
    assert dotnet["endpoints"] == ["/pay"]
    assert dotnet["capabilities"]["analysis"]["supported"] is True
    assert dotnet["capabilities"]["generation"]["supported"] is False
    assert dotnet["diagnostics"]
