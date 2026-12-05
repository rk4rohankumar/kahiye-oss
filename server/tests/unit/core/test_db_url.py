import pytest

from kahiye.core.db import sqlalchemy_url


def test_sqlalchemy_url_converts_only_libpq_urls():
    dsn = "postgresql://app_rw:app_rw_test@127.0.0.1:55432/kahiye"
    assert sqlalchemy_url(dsn) == "postgresql+psycopg://app_rw:app_rw_test@127.0.0.1:55432/kahiye"
    for other in (
        "postgres://app_rw@127.0.0.1/kahiye",
        "postgresql+psycopg://app_rw@127.0.0.1/kahiye",
        "mysql://u@h/db",
    ):
        with pytest.raises(ValueError, match="postgresql://"):
            sqlalchemy_url(other)
