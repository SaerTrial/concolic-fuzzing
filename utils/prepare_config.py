#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 Zhanpeng Huang
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE and LICENSING.md in the repository root.
"""Resolve a checked-in firmware configuration for the current checkout."""

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source = args.config.resolve()
    output = args.output.resolve()
    if source == output:
        parser.error("output must differ from the source configuration")
    try:
        config = json.loads(source.read_text())
        for region in config["flash"]:
            firmware = Path(region["file"])
            if not firmware.is_absolute():
                firmware = source.parent / firmware
            firmware = firmware.resolve(strict=True)
            if not firmware.is_file():
                raise ValueError(f"not a firmware file: {firmware}")
            region["file"] = str(firmware)
        # A symbol-list file is relative to the configuration, like flash files.
        if isinstance(config.get("symbols"), str):
            config["symbols"] = str((source.parent / config["symbols"]).resolve(strict=True))
        # So is the boot input.
        boot = config.get("boot")
        if isinstance(boot, dict) and isinstance(boot.get("input"), str):
            boot["input"] = str((source.parent / boot["input"]).resolve(strict=True))
        # And so are Python hook files; their imports still find the modules
        # next to them.
        if isinstance(config.get("hook_files"), list):
            config["hook_files"] = [str((source.parent / f).resolve(strict=True))
                                    for f in config["hook_files"]]
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(config, indent=2) + "\n")
    print(output)


if __name__ == "__main__":
    main()
