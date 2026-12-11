"""Register private archival data through the service API, preserving source timestamps."""

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def import_records(source: Path, root: Path, base: str) -> None:
    records = json.loads((source / "records.json").read_text())
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + os.environ["CITYLENS_SERVICE_TOKEN"],
    }

    def send(method, path, body, allow=()):
        request = Request(
            f"{base}/api/v1{path}", data=json.dumps(body).encode(), headers=headers, method=method
        )
        try:
            with urlopen(request, timeout=30):
                pass
        except HTTPError as error:
            if error.code not in allow:
                raise RuntimeError(f"{method} {path}: HTTP {error.code}") from error

    for worker in records["workers"]:
        send("POST", "/workers", worker)

    cameras = set()
    for entry in records["cameras"]:
        camera = entry["camera"]
        cid = camera["id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", cid) or camera["source"]["type"] != "file":
            raise ValueError(f"Expected archive camera: {cid}")
        cameras.add(cid)
        send("POST", "/cameras", camera, allow=(409,))
        send("PUT", f"/cameras/{cid}/zones", entry["zones"])

    # These ingest endpoints use stable record identities. Visibility embedded in
    # telemetry is inserted by the backend only on the first successful ingest.
    for kind in ("geometry", "events", "occupancy", "telemetry"):
        for record in records.get(kind, []):
            if record["camera_id"] not in cameras:
                raise ValueError(f"{kind}: unknown archive camera")
            send("POST", f"/ingest/{kind}", record)

    for cid in cameras:
        for name in ("processed.mp4", "preview.jpg"):
            media = source / "media" / cid / name
            if not media.is_file():
                continue
            if media.is_symlink():
                raise ValueError(f"Expected regular media file: {media}")
            dest = root / "media" / cid
            dest.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest, delete=False) as stage:
                pending = Path(stage.name)
                try:
                    with media.open("rb") as stream:
                        shutil.copyfileobj(stream, stage)
                    stage.flush()
                    pending.replace(dest / name)
                finally:
                    pending.unlink(missing_ok=True)
    print(f"Архивы зарегистрированы: {len(cameras)} камер.")


if __name__ == "__main__":
    import_records(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
