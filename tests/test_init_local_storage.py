import pytest

from marketlab.init_local_storage import initialize
from marketlab.storage import StorageError, StorageManager


def test_local_configuration_never_overwrites_or_creates_state(tmp_path):
    path = initialize(tmp_path)
    before = path.read_bytes()
    storage = StorageManager(path)
    assert storage.source_root == tmp_path.resolve()
    assert not storage.root.exists()
    with pytest.raises(FileExistsError):
        initialize(tmp_path)
    assert path.read_bytes() == before
    with pytest.raises(StorageError):
        storage.verify()
