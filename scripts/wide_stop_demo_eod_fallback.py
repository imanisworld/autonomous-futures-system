#!/usr/bin/env python3
"""Independent post-16:00 ET safety fallback for the wide-stop Tradovate DEMO lane.

The two-setup DEMO lane's own EOD close runs FIRST (its own orders only, by
id) so the 4HR exclusivity check that follows sees an account the 4HR
position owns. With no two-setup state on disk that step is a no-op.
"""

from __future__ import annotations

import json
import logging
import sys

from config.settings import load_config
from context.wide_stop_demo_runtime import run_demo_eod_fallback

logger = logging.getLogger("wide_stop_demo_eod_fallback")


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    cfg = load_config()
    try:
        from context.two_setup_demo_runtime import run_eod as run_two_setup_eod

        two_setup = run_two_setup_eod(cfg=cfg, log_dir=cfg.log_dir)
        logger.info("two-setup DEMO EOD result: %s", json.dumps(two_setup, sort_keys=True, default=str))
    except Exception:  # noqa: BLE001 — never block the 4HR fallback below
        logger.exception("two-setup DEMO EOD failed; 4HR fallback still runs")
    result = run_demo_eod_fallback(cfg=cfg, log_dir=cfg.log_dir)
    logger.info("wide-stop DEMO EOD fallback result: %s", json.dumps(result, sort_keys=True, default=str))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
