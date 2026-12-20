"""Former MySQL stored procedures as parameterised queries (TiDB has no stored procedures).

Each function takes an open cursor and returns cursor.fetchall(). Dictionary cursors get dict rows
because every column is aliased in SQL; plain cursors get tuples in the same column order.
"""


def _all(cursor, sql, params=()):
    cursor.execute(sql, params)
    return cursor.fetchall()


# Explicit list: TiDB shows the my_row_id key that Azure MySQL kept invisible, and the caller reads rows by position.
_SALARY_COLS = (
    "Job, Family, Years_of_Experience, H_20, L_20, H_21, L_21, H_22, L_22, H_23, L_23, "
    "H_24, L_24, H_25, L_25, Country, DataPoints, H_26, L_26, Currency"
)


def get_salaries_country(cursor):
    return _all(cursor, "SELECT DISTINCT(Country) FROM salarydatabse ORDER BY Country")


def get_salaries_family(cursor, country):
    return _all(cursor, "SELECT DISTINCT(Family) FROM salarydatabse WHERE Country=%s ORDER BY Family", (country,))


def get_salaries_job(cursor, family, country):
    return _all(
        cursor,
        "SELECT DISTINCT(Job) FROM salarydatabse WHERE Family=%s AND Country=%s ORDER BY Job",
        (family, country),
    )


def get_salaries_yexperience(cursor, job, country):
    return _all(
        cursor,
        "SELECT DISTINCT(Years_of_Experience) FROM salarydatabse WHERE Job=%s AND Country=%s",
        (job, country),
    )


def get_salaries_ychart(cursor, family, job, exp, country):
    return _all(
        cursor,
        "SELECT " + _SALARY_COLS + " FROM salarydatabse WHERE Family=%s AND Job=%s AND Years_of_Experience=%s AND Country=%s",
        (family, job, exp, country),
    )


def get_assessment_job_titles(cursor, job_function):
    return _all(cursor, "SELECT * FROM job_title WHERE job_functionality_id=%s", (job_function,))


def get_assessment(cursor, job_field, job_title):
    """Rows (Id, Title, descr, isCore): job-title competencies, else job-function ones, then core ones."""
    rows = _all(
        cursor,
        "SELECT Id, title AS Title, descr, 0 AS isCore FROM functional_competency_by_jobtitle WHERE job_title_id=%s",
        (job_title,),
    )
    if not rows:
        rows = _all(
            cursor,
            "SELECT Id, title AS Title, descr, 0 AS isCore FROM functional_competency_by_jobfunctionality "
            "WHERE job_functionality_id=%s",
            (job_field,),
        )
    core = "core_competency_pharmaceutical" if job_field == 13 else "core_competency"
    return list(rows) + list(_all(cursor, f"SELECT Id, title AS Title, `desc` AS descr, 1 AS isCore FROM {core}"))


def get_results(cursor, username):
    return _all(
        cursor,
        "SELECT job.title AS title, c.username AS email, c.score AS score "
        "FROM competency_assessment c JOIN job_title job ON c.jobTitle=job.Id WHERE c.username=%s "
        "UNION ALL "
        "SELECT job_title.title, extra.email, extra.score FROM competency_assessment_extra extra "
        "JOIN competency_assessment c ON c.Id=extra.competency_Id "
        "JOIN job_title ON job_title.Id=c.jobTitle WHERE c.username=%s "
        "UNION ALL "
        "SELECT CONCAT(t.title,' - ',a.type), a.name, a.score FROM competency_assessment_resume_jd a "
        "JOIN competency_assessment c ON a.Id=c.Id JOIN job_title t ON c.jobTitle=t.Id WHERE a.name=%s "
        "ORDER BY title",
        (username, username, username),
    )


def get_results_admin(cursor, username):
    return _all(
        cursor,
        "SELECT users.manager_account AS manager, NULL AS ref, users.username AS email, "
        "title.title AS title, c.score AS score "
        "FROM users JOIN competency_assessment c ON users.username=c.username "
        "JOIN job_title title ON title.Id=c.jobTitle WHERE admin_account=%s "
        "UNION ALL "
        "SELECT users.manager_account, users.username, extra.email, title.title, extra.score "
        "FROM users JOIN competency_assessment c ON users.username=c.username "
        "JOIN job_title title ON title.Id=c.jobTitle "
        "JOIN competency_assessment_extra extra ON extra.competency_Id=c.Id WHERE admin_account=%s",
        (username, username),
    )


def get_results_manager(cursor, username):
    return _all(
        cursor,
        "SELECT NULL AS ref, users.username AS email, title.title AS title, c.score AS score "
        "FROM users JOIN competency_assessment c ON users.username=c.username "
        "JOIN job_title title ON title.Id=c.jobTitle WHERE manager_account=%s "
        "UNION ALL "
        "SELECT users.username, extra.email, title.title, extra.score "
        "FROM users JOIN competency_assessment c ON users.username=c.username "
        "JOIN job_title title ON title.Id=c.jobTitle "
        "JOIN competency_assessment_extra extra ON extra.competency_Id=c.Id WHERE manager_account=%s "
        "UNION ALL "
        "SELECT NULL, a.name, CONCAT(t.title,' - ',a.type), a.score FROM competency_assessment_resume_jd a "
        "JOIN competency_assessment c ON a.Id=c.Id JOIN users ON users.username=a.name "
        "JOIN job_title t ON c.jobTitle=t.Id WHERE manager_account=%s",
        (username, username, username),
    )
