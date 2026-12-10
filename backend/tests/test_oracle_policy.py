import pytest
from backend.oracle_policy import oracle_expenditure_date


@pytest.mark.parametrize("host", ["https://oracle.example", "https://tenant.fa.oraclecloud.com", "https://oraclepdemos.com.evil.example"])
def test_demo_mapping_never_changes_production_dates(monkeypatch, host):
    monkeypatch.setenv("ORACLE_FUSION_BASE", host)
    monkeypatch.setenv("ORACLE_DEMO_DATE_OVERRIDES", '{"SFI20001/217":"2019-03-30"}')
    assert oracle_expenditure_date("SFI20001", "217", "2026-11-13") == "2026-11-13"


def test_date_mapping_requires_explicit_project_and_task(monkeypatch):
    monkeypatch.setenv("ORACLE_FUSION_BASE", "https://tenant.oraclepdemos.com")
    monkeypatch.setenv("ORACLE_DEMO_DATE_OVERRIDES", '{"SFI20001/217":"2019-03-30"}')
    assert oracle_expenditure_date("SFI20001", "217", "2026-11-13") == "2019-03-30"
    assert oracle_expenditure_date("SFI20001", "100", "2026-11-13") == "2026-11-13"
    assert oracle_expenditure_date("PEC20005", "217", "2026-11-13") == "2026-11-13"


def test_no_override_preserves_date_even_in_demo(monkeypatch):
    monkeypatch.delenv("ORACLE_DEMO_DATE_OVERRIDES", raising=False)
    monkeypatch.setenv("ORACLE_FUSION_BASE", "https://tenant.oraclepdemos.com")
    assert oracle_expenditure_date("SFI20001", "217", "2026-11-13") == "2026-11-13"


def test_invalid_mapping_is_rejected(monkeypatch):
    monkeypatch.setenv("ORACLE_FUSION_BASE", "https://tenant.oraclepdemos.com")
    monkeypatch.setenv("ORACLE_DEMO_DATE_OVERRIDES", '{"SFI20001/217":"not-a-date"}')
    with pytest.raises(ValueError):
        oracle_expenditure_date("SFI20001", "217", "2026-11-13")
