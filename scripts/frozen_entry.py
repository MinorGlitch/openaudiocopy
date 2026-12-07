"""Dispatch packaged helpers before creating the GUI or application state."""

import sys


def main() -> int:
    if sys.argv[1:2] == ["--vendor-helper"]:
        from frozen_vendor_helper import main as helper_main

        return helper_main(sys.argv[2:])

    if sys.argv[1:2] == ["--database-worker"]:
        from openaudiocopy.importing.eac.worker import main as worker_main

        del sys.argv[1]
        return worker_main()

    if sys.argv[1:2] == ["--packaging-smoke-test"]:
        from frozen_smoke import main as smoke_main

        return smoke_main()

    from openaudiocopy.app import main as application_main

    return application_main()


if __name__ == "__main__":
    raise SystemExit(main())
