import pytest

from opus_api.repositories import procedures as p


class FakeCursor:
    """Records (sql, params); `rows` is a list of canned result sets consumed in order."""

    def __init__(self, *result_sets):
        self.sets, self.calls, self._last = list(result_sets), [], []

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        self._last = self.sets.pop(0) if self.sets else []

    def fetchall(self):
        return self._last


EVIL = "x'; DROP TABLE users; --"


@pytest.mark.parametrize("fn,args,expected", [
    (p.get_salaries_country, (), ()),
    (p.get_salaries_family, (EVIL,), (EVIL,)),
    (p.get_salaries_job, (EVIL, "EG"), (EVIL, "EG")),
    (p.get_salaries_yexperience, (EVIL, "EG"), (EVIL, "EG")),
    (p.get_salaries_ychart, ("f", EVIL, "3", "EG"), ("f", EVIL, "3", "EG")),
    (p.get_assessment_job_titles, (EVIL,), (EVIL,)),
    (p.get_results, (EVIL,), (EVIL,) * 3),
    (p.get_results_admin, (EVIL,), (EVIL,) * 2),
    (p.get_results_manager, (EVIL,), (EVIL,) * 3),
])
def test_params_are_separate_and_never_in_sql(fn, args, expected):
    cur = FakeCursor([("row",)])
    assert fn(cur, *args) == [("row",)]
    sql, params = cur.calls[0]
    assert params == expected
    assert "DROP TABLE" not in sql and sql.count("%s") == len(expected)


def test_assessment_falls_back_to_functionality_when_title_rows_empty():
    cur = FakeCursor([], [(1, "F", "d", 0)], [(9, "C", "d", 1)])
    rows = p.get_assessment(cur, 5, 7)
    assert [c[0].split("FROM")[1].split()[0] for c in cur.calls] == [
        "functional_competency_by_jobtitle", "functional_competency_by_jobfunctionality", "core_competency"]
    assert cur.calls[0][1] == (7,) and cur.calls[1][1] == (5,)
    assert rows == [(1, "F", "d", 0), (9, "C", "d", 1)]


def test_assessment_skips_fallback_when_title_rows_exist():
    cur = FakeCursor([(1, "T", "d", 0)], [(9, "C", "d", 1)])
    rows = p.get_assessment(cur, 5, 7)
    assert len(cur.calls) == 2 and "jobfunctionality" not in cur.calls[1][0]
    assert rows == [(1, "T", "d", 0), (9, "C", "d", 1)]


def test_assessment_pharma_uses_pharma_core_table():
    cur = FakeCursor([(1, "T", "d", 0)], [])
    p.get_assessment(cur, 13, 7)
    assert "core_competency_pharmaceutical" in cur.calls[1][0]


def test_assessment_sql_aliases_give_dict_keys():
    cur = FakeCursor([{"Id": 1, "Title": "T", "descr": "d", "isCore": 0}], [{"Id": 2, "Title": "C", "descr": "d", "isCore": 1}])
    rows = p.get_assessment(cur, 5, 7)
    assert all(set(r) == {"Id", "Title", "descr", "isCore"} for r in rows)
    for sql, _ in cur.calls:
        assert "AS Title" in sql and "AS isCore" in sql


class _SqlCursor:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=()):
        self.sql.append(sql)

    def fetchall(self):
        return [(1, "t", "d", 0)]


def test_ychart_selects_explicit_columns_not_tidb_row_id():
    from opus_api.repositories import procedures
    cur = _SqlCursor()
    procedures.get_salaries_ychart(cur, "f", "j", "e", "c")
    assert "SELECT *" not in cur.sql[0] and "my_row_id" not in cur.sql[0]
    assert cur.sql[0].startswith("SELECT Job, Family, Years_of_Experience")


def test_core_competency_reads_desc_column():
    from opus_api.repositories import procedures
    cur = _SqlCursor()
    procedures.get_assessment(cur, 1, 2)
    assert "`desc` AS descr" in cur.sql[-1]
