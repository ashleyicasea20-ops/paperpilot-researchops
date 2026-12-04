"""The historical native PostgreSQL permission remains revision 0001 only."""
from unittest.mock import Mock
import pytest
from tests.postgres import migrations, safety
from tests.postgres.settings import PgSafetyError

@pytest.mark.parametrize("revision",["20261203_0005","head","20261203_0004:20261203_0005","20261203_0006","20261203_0005:20261203_0006"])
def test_native_migration_permission_rejects_chunk_revision(settings,opt_in,snapshot,mock_connection,monkeypatch,revision):
    monkeypatch.setattr(safety,"read_snapshot",Mock(return_value=snapshot))
    config=migrations.prepare_test_migration(mock_connection,settings,opt_in)
    with pytest.raises(PgSafetyError):migrations.require_test_migration_connection(config,mock_connection,revision)
