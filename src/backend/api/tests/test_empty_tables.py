"""``conftest._empty_tables`` must leave what ``TRUNCATE … CASCADE`` leaves.

It runs before every database test, so a gap here leaks rows between tests, and
a quiet return to TRUNCATE for every table makes the suite several times slower.
"""

import pytest

from api.tests.conftest import _DELETE_MAX_BYTES, _empty_tables


@pytest.fixture
def family(db_conn):
    """parent <- child <- grandchild by foreign key, plus an unrelated table."""
    with db_conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE et_parent (id int PRIMARY KEY, pad text);
            CREATE TABLE et_child (
                id int PRIMARY KEY, parent_id int NOT NULL REFERENCES et_parent
            );
            CREATE TABLE et_grandchild (child_id int NOT NULL REFERENCES et_child);
            CREATE TABLE et_unrelated (id int);
            INSERT INTO et_parent VALUES (1, '');
            INSERT INTO et_child VALUES (1, 1);
            INSERT INTO et_grandchild VALUES (1);
            INSERT INTO et_unrelated VALUES (1);
            """
        )
    db_conn.commit()
    yield db_conn
    db_conn.rollback()
    with db_conn.cursor() as cur:
        cur.execute("DROP TABLE et_grandchild, et_child, et_parent, et_unrelated")
    db_conn.commit()


def _one(conn, query):
    with conn.cursor() as cur:
        cur.execute(query)
        return next(iter(cur.fetchone().values()))


def _file_of(conn, table):
    return _one(conn, f"SELECT pg_relation_filenode('{table}')")


def test_it_empties_every_table_that_references_the_named_one(family):
    _empty_tables(family, "et_parent")

    for table in ("et_parent", "et_child", "et_grandchild"):
        assert _one(family, f"SELECT count(*) FROM {table}") == 0, table
    assert _one(family, "SELECT count(*) FROM et_unrelated") == 1


def test_foreign_keys_are_enforced_again_afterwards(family):
    import psycopg2

    _empty_tables(family, "et_parent")

    with family.cursor() as cur, pytest.raises(psycopg2.errors.ForeignKeyViolation):
        cur.execute("INSERT INTO et_child VALUES (1, 999)")


def test_small_tables_keep_their_files(family):
    """The speedup itself: TRUNCATE would give each table a new file."""
    before = [_file_of(family, t) for t in ("et_parent", "et_child")]

    _empty_tables(family, "et_parent")

    assert [_file_of(family, t) for t in ("et_parent", "et_child")] == before


def test_a_table_that_grew_goes_back_to_zero_pages(family):
    with family.cursor() as cur:
        cur.execute(
            "INSERT INTO et_parent SELECT n, repeat('x', 500) FROM generate_series(2, 400) n"
        )
    family.commit()
    assert _one(family, "SELECT pg_relation_size('et_parent')") > _DELETE_MAX_BYTES

    _empty_tables(family, "et_parent")

    assert _one(family, "SELECT pg_relation_size('et_parent')") == 0


def test_an_analyzed_table_loses_its_statistics(family):
    """Leftover statistics would change the plan a later EXPLAIN test sees."""
    with family.cursor() as cur:
        cur.execute("ANALYZE et_parent")
    family.commit()
    reltuples = "SELECT reltuples FROM pg_class WHERE oid = 'et_parent'::regclass"
    assert _one(family, reltuples) == 1

    _empty_tables(family, "et_parent")

    assert _one(family, reltuples) == -1


def test_a_misspelled_table_is_an_error(db_conn):
    import psycopg2

    with pytest.raises(psycopg2.errors.UndefinedTable):
        _empty_tables(db_conn, "no_such_table")
    db_conn.rollback()
