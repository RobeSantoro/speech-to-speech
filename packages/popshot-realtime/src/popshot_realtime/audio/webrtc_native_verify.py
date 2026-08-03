from __future__ import annotations

import json

from popshot_realtime.audio.webrtc import verify_native_library


def main() -> int:
    statistics = verify_native_library()
    print(json.dumps(statistics.__dict__, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
