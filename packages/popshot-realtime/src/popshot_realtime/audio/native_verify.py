from __future__ import annotations

import json

from popshot_realtime.audio.coreaudio import verify_native_library


def main() -> int:
    print(json.dumps(verify_native_library(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
