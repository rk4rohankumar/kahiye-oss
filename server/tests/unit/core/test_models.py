from kahiye.core.models import Base


def test_constraint_and_index_names_fit_postgres_limit():
    names = [item.name for table in Base.metadata.tables.values() for item in (*table.constraints, *table.indexes)]
    assert None not in names
    assert [name for name in names if len(str(name)) > 63] == []
