import pytest

from evals.thai_quality import format_report, run_all


@pytest.mark.eval
def test_thai_quality_evals_with_fake_model():
    report = run_all(live=False)
    assert not report.failed, format_report(report)
