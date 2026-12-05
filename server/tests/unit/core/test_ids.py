import uuid

from kahiye.core.ids import new_id


def test_new_id_is_uuid7_and_time_ordered():
    ids = [new_id() for _ in range(100)]
    assert all(isinstance(value, uuid.UUID) and value.version == 7 for value in ids)
    assert sorted(ids) == ids
    assert len(set(ids)) == 100
