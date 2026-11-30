#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2025-2026 Zhanpeng Huang
# SPDX-License-Identifier: GPL-3.0-only
# See LICENSE and LICENSING.md in the repository root.
"""Check Python hooks in both emulators.

1. Examples: each example's aflConfigurationPython.json gives the same runs as
   its aflConfiguration.json, which uses the C hooks: the same log and output
   apart from the hook names, the same exit code and, in the concolic
   executor, the same new inputs. The STM32H7S78-DK example is also run with
   its boot section.
2. API: tests/python/api_hooks.py checks every call on `cpu`, and its errors.
3. Imports: modules next to a hook file, packages, PYTHONPATH and Python's own
   C modules.
4. Mistakes: a broken hook file stops the engine at startup and says why; a
   failing hook aborts the run and prints its traceback.
5. Fork server (needs AFLplusplus/afl-showmap): every fuzzing run starts from
   the state the hook files had after their import.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STM32 = ROOT / "fw-example/stm32h7s78-dk"
NUCLEO = ROOT / "fw-example/nucleo753zi"
API = ROOT / "tests/python/api_hooks.py"
ENGINES = (
    ("triforce-qemu", "rehost-fuzzing", "-aflFile", "afl_fuzzing_log"),
    ("concolic-executor", "concolic-execution", "-replayFile", "concolic_replay"),
)
FUZZER = ENGINES[0]


def nucleo_boots():
    """All 0xfc, except three MMIO reads in the clock setup, which the concolic
    executor solved. With it the NUCLEO firmware reaches its main loop, where
    the hooks are; with 0xfc alone it never gets there."""
    data = bytearray(b"\xfc" * 4096)
    data[40] = 0x18     # RCC_CFGR, read for the clock frequency: the PLL drives the clock
    data[184] = 0x00    # RCC_CFGR, polled after the clock switch: HSI drives it, as asked
    data[196] = 0x00    # FLASH_ACR: latency 0, so the firmware need not lower it
    return bytes(data)


def run(folder, engine, config, seed, env=None, binary=None):
    """Run one input; return (exit code, stdout, stderr, log, new inputs)."""
    name, machine, input_option, log_flag = engine
    folder.mkdir(parents=True)
    log = folder / "trace.log"
    result = subprocess.run(
        [str(binary or ROOT / name / "build/qemu-system-arm"), "-M", machine,
         "-display", "none", "-kernel", str(config), input_option, str(seed),
         "-d", log_flag, "-D", str(log)],
        timeout=300, cwd=ROOT, capture_output=True,
        env=dict(os.environ, SYMCC_MEMORY_INPUT="1", SYMCC_OUTPUT_DIR=str(folder), **(env or {})),
    )
    solved = {f.name: f.read_bytes() for f in folder.iterdir() if f.name != "trace.log"}
    text = log.read_text(errors="replace") if log.exists() else ""
    return result.returncode, result.stdout, result.stderr.decode(errors="replace"), text, solved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True,
                        help="new directory in which to keep configurations, inputs and logs")
    out = parser.parse_args().output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    passed = failed = 0

    def check(what, ok, detail=""):
        nonlocal passed, failed
        passed, failed = passed + bool(ok), failed + (not ok)
        print(f"{'ok  ' if ok else 'FAIL'} {what}" + (f"\n     {detail}" if detail and not ok else ""))

    def prepare(source, name):
        """The configuration with its files resolved, as utils/prepare_config.py does."""
        path = out / f"{name}.json"
        subprocess.run([sys.executable, str(ROOT / "utils/prepare_config.py"), str(source),
                        str(path)], check=True, stdout=subprocess.DEVNULL)
        return json.loads(path.read_text())

    def config(name, conf):
        path = out / f"{name}.json"
        path.write_text(json.dumps(conf, indent=2) + "\n")
        return path

    def data(name, content):
        path = out / name
        path.write_bytes(content)
        return path

    def file(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    stm32_c = prepare(STM32 / "aflConfiguration.json", "stm32-c")
    stm32_py = prepare(STM32 / "aflConfigurationPython.json", "stm32-python")
    fc = data("fc", b"\xfc" * 4096)

    # ---- 1. Examples ----
    boot_c = prepare(STM32 / "aflConfigurationBoot.json", "stm32-boot-c")
    to_py = {c["hook"]: p["hook"] for p, c in zip(stm32_py["patch"], stm32_c["patch"])}
    boot_py = dict(boot_c, hook_files=stm32_py["hook_files"],
                   patch=[dict(p, hook=to_py[p["hook"]]) for p in boot_c["patch"]])
    examples = (
        ("stm32", stm32_c, stm32_py, {
            "fc": fc,
            "zero": data("zero", bytes(4096)),      # never gets past a status register
            "key-s": data("key-s", b"\xfc" * 1664 + b"s" + b"\xfc" * 2431),   # %d output
        }),
        ("stm32-boot", boot_c, boot_py, {"after-boot": data("after-boot", b"\xfc" * 2436)}),
        ("nucleo", prepare(NUCLEO / "aflConfiguration.json", "nucleo-c"),
         prepare(NUCLEO / "aflConfigurationPython.json", "nucleo-python"), {
            "boots": data("nucleo-boots", nucleo_boots()),
        }),
    )
    for example, c_conf, py_conf, inputs in examples:
        names = {p["hook"]: c["hook"] for p, c in zip(py_conf["patch"], c_conf["patch"])}
        pattern = "|".join(map(re.escape, names))
        # A hook name appears as "[name_3]", "-> name" and "hook name ->".
        rename = re.compile(rf"(?<=\[)({pattern})(?=_\d+\])|(?<=-> )({pattern})$|"
                            rf"(?<=hook )({pattern})(?= ->)", re.M)

        def same_names(text):
            if isinstance(text, bytes):
                return same_names(text.decode("latin-1")).encode("latin-1")
            return rename.sub(lambda m: names[m.group(0)], text)

        c_path, py_path = config(f"{example}-c", c_conf), config(f"{example}-python", py_conf)
        for engine in ENGINES:
            for case, seed in inputs.items():
                where = out / "examples" / example / engine[0] / case
                c = run(where / "c", engine, c_path, seed)
                py = run(where / "python", engine, py_path, seed)
                what = f"{engine[0]}: {example}: {case}:"
                if case != "zero":
                    check(f"{what} the Python hooks ran",
                          any(f"[{n}_".encode() in py[1] for n in names), py[2][-300:])
                check(f"{what} same exit code ({c[0]})", py[0] == c[0], py[2][-300:])
                check(f"{what} same log", same_names(py[3]) == c[3])
                check(f"{what} same output", same_names(py[1]) == c[1])
                check(f"{what} same {len(c[4])} new inputs", py[4] == c[4])

    # ---- 2. API ----
    api_conf = dict(stm32_c, hook_files=[str(API)],
                    patch=[dict(p, hook="api_uart_receive") if p["hook"] == "uart_recv" else p
                           for p in stm32_c["patch"]])
    api = config("api", api_conf)
    for engine in ENGINES:
        code, stdout, stderr, log, _ = run(out / "api" / engine[0], engine, api, fc)
        lines = [line for line in stdout.decode(errors="replace").splitlines()
                 if line.startswith("api ")]
        fails = [line for line in lines if line.startswith("api FAIL")]
        oks = [line for line in lines if line.startswith("api ok ")]
        # "api done N" follows the N checks of the first call.
        done = [i for i, line in enumerate(lines) if line.startswith("api done ")]
        check(f"{engine[0]}: api: the run ends normally", code == 0, stderr[-500:])
        check(f"{engine[0]}: api: every check ran",
              len(done) == 1 and lines[done[0]] == f"api done {done[0]}", lines[-3:])
        check(f"{engine[0]}: api: {len(oks)} checks pass", not fails, "\n     ".join(fails))
        check(f"{engine[0]}: api: module state lasts from one call to the next",
              "api ok module state lasts from one call to the next" in lines)
        check(f"{engine[0]}: api: log() writes to the engine's log",
              "api: hello from the log" in log)

    # ---- 3. Imports ----
    imports = out / "imports"
    file(imports / "hooks/helper.py", "VALUE = 'sibling'\n")
    file(imports / "hooks/pkg/__init__.py", "")
    file(imports / "hooks/pkg/sub.py", "VALUE = 'package'\n")
    file(imports / "elsewhere/on_path.py", "VALUE = 'PYTHONPATH'\n")
    file(imports / "other/second.py",
         "from fwhooks import hook\nimport second_helper\n\n"
         "@hook\ndef second_hook(cpu):\n    pass\n")
    file(imports / "other/second_helper.py", "")
    file(imports / "hooks/main.py",
         "import array, json, math, zlib, _struct     # Python's own modules, some in C\n"
         "from fwhooks import hook\n"
         "import helper, on_path\n"
         "from pkg.sub import VALUE\n\n"
         "@hook\n"
         "def imports_receive(cpu):\n"
         "    cpu.input_to_guest(cpu.arg(1), cpu.arg(2) & 0xffff)\n"
         "    cpu.set_ret(0)\n"
         "    print('imports:', helper.VALUE, VALUE, on_path.VALUE, math.isqrt(144),\n"
         "          zlib.crc32(b'hook'), json.dumps([1]), array.array('B', b'ok').tobytes(),\n"
         "          flush=True)\n")
    imports_conf = dict(stm32_c, hook_files=["hooks/main.py", "other/second.py"],
                        patch=[dict(p, hook="imports_receive") if p["hook"] == "uart_recv" else p
                               for p in stm32_c["patch"]])
    imports_config = imports / "config.json"
    imports_config.write_text(json.dumps(imports_conf, indent=2) + "\n")
    expected = (f"imports: sibling package PYTHONPATH 12 {__import__('zlib').crc32(b'hook')} "
                "[1] b'ok'").encode()
    for engine in ENGINES:
        code, stdout, stderr, _, _ = run(imports / engine[0], engine, imports_config, fc,
                                         env={"PYTHONPATH": str(imports / "elsewhere")})
        check(f"{engine[0]}: imports: sibling, package, PYTHONPATH and C modules",
              code == 0 and expected in stdout, stderr[-500:] or stdout[-200:])

    # ---- 4. Mistakes ----
    broken = out / "broken"

    def with_file(case, source, patch=None, **changes):
        """The C configuration plus one hook file, `patch` names -> hooks."""
        path = file(broken / f"{case}.py", source) if source is not None else None
        conf = dict(stm32_c, hook_files=[str(path)] if path else [])
        conf.update(changes)
        conf["patch"] = [dict(p, hook=(patch or {}).get(p["hook"], p["hook"]))
                         for p in stm32_c["patch"]]
        return config(f"broken-{case}", conf)

    hook_header = "from fwhooks import hook\n\n@hook\n"
    receive = {"uart_recv": "receive"}
    startup = (
        ("syntax", with_file("syntax", hook_header + "def receive(cpu)\n    pass\n", receive),
         "SyntaxError: expected ':'"),
        ("import error", with_file("imports", "import no_such_module\n"),
         "ModuleNotFoundError: No module named 'no_such_module'"),
        ("exception at import", with_file("at_import", "1 / 0\n"),
         "ZeroDivisionError: division by zero"),
        ("sys.exit at import", with_file("exits", "import sys\nsys.exit(3)\n"), "SystemExit: 3"),
        ("missing file", with_file("missing", None, hook_files=["no-such-file.py"]),
         "hook_files[0]: cannot find"),
        ("not a .py file", with_file("not_py", None, hook_files=[str(STM32 / "boot.bin")]),
         "is not a Python file (.py)"),
        ("not a list", with_file("not_list", None, hook_files="hooks.py"),
         "hook_files: expected a list of file names"),
        ("not a name", with_file("not_name", None, hook_files=[1]),
         "hook_files[0]: expected a file name"),
        ("a C hook's name", with_file("c_name", hook_header + "def uart_recv(cpu):\n    pass\n"),
         'hook "uart_recv" is already registered; give this one another name'),
        ("a file listed twice", with_file("twice", None, hook_files=[str(API), str(API)]),
         "api_hooks.py is listed twice"),
        ("a module name Python uses", with_file("os", "\n"), "a module named os is already loaded"),
        ("@hook on a number", with_file("number", "from fwhooks import hook\nhook(123)\n"),
         "TypeError: a hook is a function, not 123"),
        ("an unknown hook name", with_file("unknown", "\n", {"uart_recv": "receive"}),
         'unknown hook "receive"; registered hooks: HAL_Delay, stub, uart_printf, uart_recv'),
        ("an unknown hook name lists Python hooks",
         with_file("unknown_py", hook_header + "def mine(cpu):\n    pass\n", receive),
         "registered hooks: HAL_Delay, mine, stub, uart_printf, uart_recv"),
    )
    # (case, hook source, messages, whether the traceback shows the hook's line)
    running = (
        ("raises", "def receive(cpu):\n    raise ValueError('no data')\n",
         ["ValueError: no data", "hooks: the Python hook receive failed"], True),
        ("returns a value", "def receive(cpu):\n    return 0\n",
         ["hook receive returned 0; set the value the firmware gets with cpu.set_ret()"], False),
        ("calls sys.exit", "def receive(cpu):\n    import sys\n    sys.exit(0)\n",
         ["SystemExit: 0", "RuntimeError: sys.exit() cannot end a run from a hook"], True),
        ("reads unmapped memory", "def receive(cpu):\n    cpu.mem_read(0x90000000, 4)\n",
         ["ValueError: guest 0x90000000 cannot be read"], True),
    )
    def slug(case):
        return re.sub(r"\W+", "_", case)

    for engine in ENGINES:
        for case, conf, message in startup:
            code, _, stderr, _, _ = run(broken / engine[0] / slug(case), engine, conf, fc)
            check(f"{engine[0]}: {case}: exit 1 with \"{message}\"",
                  code == 1 and message in stderr, stderr[-500:])
        for case, source, messages, line in running:
            conf = with_file(slug(case), hook_header + source, receive)
            code, _, stderr, _, _ = run(broken / engine[0] / slug(case), engine, conf, fc)
            check(f"{engine[0]}: a hook that {case}: aborts and says why",
                  code == -6 and all(m in stderr for m in messages) and
                  (not line or f"broken/{slug(case)}.py\", line" in stderr), stderr[-500:])

    # An engine built without Python hooks says so.
    nopython = out / "nopython"
    (nopython / "hooks").mkdir(parents=True)
    build = ROOT / FUZZER[0] / "build"
    for name in ("qemu-system-arm", "hooks/firmware-hooks.so"):
        shutil.copy2(build / name, nopython / name)
    code, _, stderr, _, _ = run(nopython / "run", FUZZER, config("python-only", stm32_py), fc,
                                binary=nopython / "qemu-system-arm")
    check("triforce-qemu: no Python library: exit 1 with \"built without Python hooks\"",
          code == 1 and "this engine was built without Python hooks; install python3-dev"
          in stderr, stderr[-300:])

    # ---- 5. Fork server ----
    showmap = ROOT / "AFLplusplus/afl-showmap"
    if not showmap.exists():
        print(f"skip fork server checks: {showmap} is missing")
    else:
        state = out / "fork/state.txt"
        hooks = file(out / "fork/count.py",
                     "import os\nfrom fwhooks import hook\ncalls = 0\n\n@hook\n"
                     "def count_receive(cpu):\n    global calls\n    calls += 1\n"
                     f"    with open({str(state)!r}, 'a') as f:\n"
                     "        f.write(f'{os.getpid()} {calls}\\n')\n"
                     "    cpu.input_to_guest(cpu.arg(1), cpu.arg(2) & 0xffff)\n"
                     "    cpu.set_ret(0)\n")
        fork_conf = dict(boot_c, hook_files=[str(hooks)],
                         patch=[dict(p, hook="count_receive") if p["hook"] == "uart_recv" else p
                                for p in boot_c["patch"]])
        seeds = out / "fork/inputs"
        seeds.mkdir()
        for i in range(3):
            (seeds / f"input{i}").write_bytes(b"\xfc" * 20)    # 4 keys after boot
        subprocess.run([str(showmap), "-i", str(seeds), "-o", str(out / "fork/maps"), "-t", "5000",
                        "--", str(ROOT / FUZZER[0] / "build/qemu-system-arm"), "-M", FUZZER[1],
                        "-display", "none", "-kernel", str(config("fork", fork_conf)),
                        "-aflFile", "@@"],
                       cwd=ROOT, timeout=300, capture_output=True,
                       env=dict(os.environ, AFL_QUIET="1", AFL_NO_AFFINITY="1"))
        runs = {}
        for line in (state.read_text().splitlines() if state.exists() else []):
            pid, calls = line.split()
            runs.setdefault(pid, []).append(int(calls))
        check(f"fork server: 3 runs, each counts its hook calls from 1 ({runs})",
              len(runs) == 3 and all(c == list(range(1, len(c) + 1)) and c for c in runs.values()))

    print(f"{passed} passed, {failed} failed; files kept in {out}")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
