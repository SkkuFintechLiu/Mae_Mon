"""Create machine-local storage paths without creating state or granting permissions."""
import json
from pathlib import Path


def initialize(root):
    root = Path(root).resolve()
    target = root / "config" / "storage.json"
    config = {
        "schema_version": 1,
        "project_id": "marketlab-local-uninitialized",
        "source_root": str(root),
        "state_root": str(root / ".marketlab" / "state"),
        "backup_root": str(root / ".marketlab" / "backups"),
        "inventory_path": str(root / ".marketlab" / "backups" / "inventory.json"),
        "active_namespace": "local_uninitialized",
        "backup_interval_seconds": 3600,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as file:
        json.dump(config, file, indent=2)
        file.write("\n")
    return target


if __name__ == "__main__":
    print(initialize(Path(__file__).resolve().parent.parent))
