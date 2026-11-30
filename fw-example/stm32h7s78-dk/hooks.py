"""This board's own Python hook, used by aflConfigurationPython.json.

The hooks that any STM32 HAL firmware can use are in ../common/stm32_hal.py,
which the configuration lists first.
"""
from fwhooks import hook


@hook
def hal_uart_receive(cpu):
    """HAL_UART_Receive(huart, buf, size, timeout) -> HAL_OK. (C: uart_recv)

    The buffer gets the next `size` bytes of the input.
    """
    cpu.input_to_guest(cpu.arg(1), cpu.arg(2) & 0xffff)
    cpu.set_ret(0)
