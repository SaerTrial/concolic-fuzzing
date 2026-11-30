"""Checks of every call in the Python hook API, for tests/check_python_hooks.py.

`api_uart_receive` replaces HAL_UART_Receive in the STM32H7S78-DK example. On
its first call it runs the checks below and prints "api ok <check>" or
"api FAIL <check>: <detail>" for each, then "api done <number of checks>".
Every call then takes its input byte as the C hook uart_recv does, so the run
goes on as usual.
"""
import threading

import fwhooks
from fwhooks import hook, log

KEY = 0x2000ffe3        # HAL_UART_Receive(&huart, &key, 1, 100): the stack byte `key`
ENTRY = 0x08004d50      # HAL_UART_Receive, the patched block
SPARE = 0x24010ff8      # SRAM the firmware does not use; 8 bytes before a page boundary
RAM_END = 0x24020000    # the end of SRAM; nothing is mapped after it
FLASH = 0x08000000
UNMAPPED = 0x90000000
calls = checks = 0


def check(name, ok, detail=""):
    global checks
    checks += 1
    print(f"api {'ok' if ok else 'FAIL'} {name}" + ("" if ok else f": {detail}"), flush=True)


def raises(error, function, *args):
    """Check that function(*args) raises `error`; answer what it raised."""
    try:
        function(*args)
    except error:
        return True, ""
    except BaseException as other:      # noqa: B036 - the check reports it
        return False, repr(other)
    return False, "nothing raised"


def first_call(cpu):
    # Arguments and registers.
    check("arg(1) is the buffer", cpu.arg(1) == KEY, hex(cpu.arg(1)))
    check("arg(2) is the length", cpu.arg(2) == 1, cpu.arg(2))
    check("arg(3) is the timeout", cpu.arg(3) == 100, cpu.arg(3))
    check("arg(n) is r<n> for n < 4",
          [cpu.arg(n) for n in range(4)] == [cpu.reg_read(f"r{n}") for n in range(4)])
    sp = cpu.reg_read("sp")
    check("arg(4) is the word at sp",
          cpu.arg(4) == int.from_bytes(cpu.mem_read(sp, 4), "little"))
    check("sp is r13, lr is r14", sp == cpu.reg_read("r13") and
          cpu.reg_read("lr") == cpu.reg_read("r14"))
    check("register names ignore case", cpu.reg_read("SP") == sp and
          cpu.reg_read("R1") == cpu.arg(1))
    check("pc is the patched address", cpu.reg_read("pc") == ENTRY, hex(cpu.reg_read("pc")))
    r12 = cpu.reg_read("r12")
    cpu.reg_write("r12", 0x12345678)
    check("reg_write then reg_read", cpu.reg_read("r12") == 0x12345678)
    cpu.reg_write("r12", -1)
    check("reg_write(-1) gives 0xffffffff", cpu.reg_read("r12") == 0xffffffff,
          hex(cpu.reg_read("r12")))
    cpu.reg_write("r12", r12)
    cpu.set_ret(-2)
    check("set_ret sets r0", cpu.reg_read("r0") == 0xfffffffe, hex(cpu.reg_read("r0")))

    # Memory.
    data = cpu.mem_read(KEY, 1)
    check("mem_read returns bytes", type(data) is bytes and len(data) == 1, repr(data))
    check("mem_read of 0 bytes", cpu.mem_read(KEY, 0) == b"")
    cpu.mem_write(SPARE, bytes(range(16)))
    check("mem_write then mem_read, across a page", cpu.mem_read(SPARE, 16) == bytes(range(16)))
    cpu.mem_write(SPARE, bytearray(b"ab"))
    cpu.mem_write(SPARE + 2, memoryview(b"cd"))
    check("mem_write takes bytearray and memoryview", cpu.mem_read(SPARE, 4) == b"abcd")
    cpu.mem_write(KEY, b"Z")
    cpu.input_to_guest(KEY, 1)
    check("input_to_guest stores the next input byte", cpu.mem_read(KEY, 1) == b"\xfc",
          repr(cpu.mem_read(KEY, 1)))
    log("api: hello from the log\n")

    # Memory the guest cannot use raises ValueError, naming the first bad
    # address, and the guest goes on as if nothing happened.
    flash = cpu.mem_read(FLASH, 4)
    check("mem_read of flash", len(flash) == 4)
    edge = cpu.mem_read(RAM_END - 2, 2)
    other = bytes(b ^ 0xff for b in edge) + b"zz"      # differs from what is there
    for name, function, args, message in (
        ("mem_read of unmapped memory", cpu.mem_read, (UNMAPPED, 4),
         "guest 0x90000000 cannot be read"),
        ("mem_read that runs past RAM", cpu.mem_read, (RAM_END - 2, 4),
         "guest 0x24020000 cannot be read"),
        ("mem_write to flash", cpu.mem_write, (FLASH, b"x"),
         "guest 0x8000000 is not writable RAM"),
        ("mem_write to unmapped memory", cpu.mem_write, (UNMAPPED, b"x"),
         "guest 0x90000000 is not writable RAM"),
        ("mem_write that runs past RAM", cpu.mem_write, (RAM_END - 2, other),
         "guest 0x24020000 is not writable RAM"),
        ("input_to_guest to flash", cpu.input_to_guest, (FLASH, 1),
         "guest 0x8000000 is not writable RAM"),
    ):
        try:
            function(*args)
            check(f"{name} raises ValueError", False, "nothing raised")
        except ValueError as error:
            check(f"{name} raises ValueError", str(error) == message, str(error))
    check("a write that fails writes nothing",
          cpu.mem_read(FLASH, 4) == flash and cpu.mem_read(RAM_END - 2, 2) == edge)
    sp = cpu.reg_read("sp")
    cpu.reg_write("sp", UNMAPPED)
    ok, detail = raises(ValueError, cpu.arg, 4)
    check("arg(4) with the stack unmapped raises ValueError", ok, detail)
    check("arg(0) does not need the stack", cpu.arg(0) == cpu.reg_read("r0"))
    cpu.reg_write("sp", sp)

    # Mistakes raise Python errors; the engine goes on.
    for name, error, function, args in (
        ("arg() needs one argument", TypeError, cpu.arg, ()),
        ("arg(-1)", OverflowError, cpu.arg, (-1,)),
        ("arg('1')", TypeError, cpu.arg, ("1",)),
        ("arg(65)", ValueError, cpu.arg, (65,)),
        ("reg_read(0): names only", TypeError, cpu.reg_read, (0,)),
        ("reg_read('r16')", ValueError, cpu.reg_read, ("r16",)),
        ("reg_write('r0') needs a value", TypeError, cpu.reg_write, ("r0",)),
        ("mem_read(-4, 1)", OverflowError, cpu.mem_read, (-4, 1)),
        ("mem_write of a str", TypeError, cpu.mem_write, (SPARE, "text")),
        ("input_to_guest(addr) needs a size", TypeError, cpu.input_to_guest, (KEY,)),
        ("log(bytes)", TypeError, log, (b"bytes",)),
        ("Cpu() cannot be made", TypeError, fwhooks.Cpu, ()),
        ("hook(123)", TypeError, hook, (123,)),
        ("registering after startup", RuntimeError, hook, (lambda cpu: None,)),
    ):
        ok, detail = raises(error, function, *args)
        check(f"{name} raises {error.__name__}", ok, detail)

    # Another thread may not use the CPU, even while this hook runs.
    result = []
    thread = threading.Thread(target=lambda: result.append(raises(RuntimeError, cpu.arg, 0)))
    thread.start()
    thread.join()
    check("another thread cannot use cpu", result == [(True, "")], result)
    print(f"api done {checks}", flush=True)


@hook
def api_uart_receive(cpu):
    global calls
    calls += 1
    if calls == 1:
        first_call(cpu)     # it takes this call's input byte itself
    else:
        cpu.input_to_guest(cpu.arg(1), cpu.arg(2) & 0xffff)
    if calls == 2:
        check("module state lasts from one call to the next", True)
    cpu.set_ret(0)
