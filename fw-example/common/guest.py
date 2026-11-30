"""Helpers for hooks: strings in guest memory and printf-style output."""
import sys


def c_string(cpu, address, limit=511):
    """The NUL-terminated string at `address`, as bytes (at most `limit`).

    It reads one byte at a time and stops at the NUL, so it never reads past
    the string.
    """
    text = bytearray()
    while len(text) < limit:
        byte = cpu.mem_read(address + len(text), 1)
        if byte == b"\0":
            break
        text += byte
    return bytes(text)


def printf(cpu, address, first, last, size=256):
    """Format the printf format at `address` with arguments first..last.

    Like the C hook uart_printf: %d %x %p %c %s; width digits and 'l' are
    skipped. Once the arguments run out, the rest is copied as it is.
    """
    fmt = cpu.mem_read(address, size).split(b"\0")[0]
    out = bytearray()
    arg, i = first, 0
    while arg <= last:
        pct = fmt.find(b"%", i)
        if pct < 0:
            break
        out += fmt[i:pct]
        i = pct + 1
        while fmt[i:i + 1].isdigit():     # width
            i += 1
        while fmt[i:i + 1] == b"l":       # length
            i += 1
        spec = fmt[i:i + 1]
        if spec == b"s":
            out += c_string(cpu, cpu.arg(arg))
        elif spec == b"d":
            out += b"%d" % int32(cpu.arg(arg))
        elif spec in (b"x", b"p"):
            out += b"%x" % (cpu.arg(arg) & 0xffffffff)
        elif spec == b"c":
            out.append(cpu.arg(arg) & 0xff)
        if spec in (b"s", b"d", b"x", b"p", b"c"):
            arg += 1
        i += len(spec)
    return bytes(out + fmt[i:])


def int32(value):
    """A register value as a signed 32-bit number."""
    value &= 0xffffffff
    return value - (1 << 32) if value & 0x80000000 else value


def write(data):
    """Write bytes to standard output, now."""
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
