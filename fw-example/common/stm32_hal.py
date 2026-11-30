"""Python hooks that suit any firmware built on the STM32 HAL.

Both STM32 examples list this file in "hook_files". Each hook does what the C
hook of firmware-hooks named in its docstring does, so a configuration gives the
same runs with either.
"""
from fwhooks import hook

from guest import printf, write      # guest.py, next to this file


@hook
def hal_delay(cpu):
    """HAL_Delay(ms): skip the busy wait. (C: HAL_Delay)"""


@hook
def skip(cpu):
    """Return to the caller at once. Add "ret" to the patch entry when callers
    need a value. (C: stub)"""


@hook
def debug_printf(cpu):
    """printf(format, a, b, c): print on the host. (C: uart_printf)"""
    assert cpu.arg(0), "printf called with a NULL format"
    write(printf(cpu, cpu.arg(0), first=1, last=3))
