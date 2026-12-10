"""Assignment-date and Track Time regressions from the live demo matrix."""
import pytest
from backend.oracle_policy import team_eligibility


@pytest.mark.parametrize("rows,start,end,allowed", [
    ([], "2019-03-30", None, False),
    ([{"track_time": False, "start_date": "2025-01-01"}], "2026-11-14", None, True),
    ([{"track_time": None}], "2019-03-30", None, True),
    ([{"track_time": True, "start_date": "2019-10-01"}], "2019-03-30", None, False),
    ([{"track_time": True, "start_date": "2018-10-19", "end_date": "2019-04-02"}], "2019-03-30", None, True),
    ([{"track_time": True, "start_date": "2018-10-19", "end_date": "2019-04-02"}], "2019-04-02", None, True),
    ([{"track_time": True, "end_date": "2019-04-02"}], "2019-04-03", None, False),
    ([{"track_time": True, "end_date": "2019-04-02"}, {"track_time": True, "start_date": "2019-04-03"}],
     "2019-03-30", "2019-04-05", True),
    ([{"track_time": True, "end_date": "2019-04-02"}, {"track_time": True, "start_date": "2019-04-04"}],
     "2019-03-30", "2019-04-05", False),
])
def test_only_verified_assignments_covering_the_whole_period_are_eligible(rows, start, end, allowed):
    assert (team_eligibility(rows, start, end) is None) is allowed
