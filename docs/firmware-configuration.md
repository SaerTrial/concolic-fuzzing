# Writing a firmware configuration

An `aflConfiguration.json` describes the environment in which the firmware
runs: its memory map, starting CPU state, input sources, function hooks, stop
conditions, and interrupt schedule. Both custom QEMUs accept this file through
`-kernel`; the firmware image itself belongs in `flash[].file`.

This tutorial derives a configuration from
[`fw-example/stm32h7s78-dk/aflConfiguration.json`](../fw-example/stm32h7s78-dk/aflConfiguration.json)
and its matching ELF. The addresses below belong to that binary. 

## 1. Understand what the configuration controls

```mermaid
flowchart LR
    J[Configuration JSON] --> F[triforce-qemu]
    J --> C[concolic-executor]
    B[Firmware binary] --> F
    B --> C
    A[AFL++ mutations] --> F
    F --> Q[AFL queue]
    Q --> H[symcc_fuzzing_helper]
    H --> C
    C --> S[Generated candidate inputs]
    S --> H
    H --> Q
```

triforce-qemu reports coverage to AFL++ for guiding input mutation. The helper selects queued inputs for
concolic-executor, which tracks symbolic values and asks its solver for candidate
inputs. The helper feeds candidates back into the fuzzing workflow. This is the
intended feedback loop; useful coverage gains still need to be measured.

Like the example configuration, it provides a configurable ARMv7-M environment, by adding an MMIO range which would be fed with fuzzing inputs;
Accesses to otherwise unassigned addresses out of that range would not use the fuzz stream and hit the normal decode error.
Additionally, the cpu model "cortex-m7" selects NVIC of ARMv7-M to drive interrupt handling.

## 2. Collect evidence from the firmware

Start with the matching ELF, raw flash image if available, linker script/map,
and startup code. For firmware without symbols, try [binbloom](https://github.com/quarkslab/binbloom) to find a loading address.
It is best if you have knowledge about its chips, then you could find its datasheet online.

In case that you have ELF binary. Use your favorite tools to inspect information about flash, RAM, the loading address, the vector table , etc.

## 3. Define RAM, flash, and the reset mapping

Use quoted hexadecimal strings for addresses and sizes:

```json
{
  "ram": [
    {"name": "SRAM", "addr": "0x24000000", "size": "0x20000"},
    {"name": "DTCM", "addr": "0x20000000", "size": "0x20000"}
  ],
  "flash": [
    {
      "name": "code flash#0",
      "addr": "0x08000000",
      "size": "0x20000",
      "alias_at": "0x0",
      "file": "stm32h7s78-dk.bin"
    }
  ]
}
```

Each region covers `[addr, addr + size)`. Here each region is 128 KiB. The SRAM
range covers the ELF's data and RTT addresses, and the DTCM range covers the
stack. These are the example's emulated regions, not a claim about the board's
complete physical memory capacity.

`alias_at` maps the same flash bytes at a second address. With the vector table
at the beginning of this image, the zero alias makes its initial stack and reset
vectors available at `0x0` and `0x4`. Later, this firmware's `SystemInit` sets
VTOR to `0x08000000`. An alias does not relocate instructions or repair a binary
linked for a different address.

`file` is relative to the JSON file's directory, not the shell's current
directory. In the working directory above, save the JSON beside the extracted
binary. Absolute filenames also work.

Optional `file_offset` and `file_bytes` select part of an input file. Unlike
addresses, both are JSON integers, for example `"file_offset": 512` and
`"file_bytes": 4096`. Omit `file_offset` for offset zero: the current loader
asserts that an explicitly requested seek returns a positive offset. Ensure
the selected bytes exist and fit within `size`.

## 4. Select the CPU and starting state

```json
{
  "cpu_model": "cortex-m7",
  "entry_address": "0x080024cd"
}
```

The current machine definitions list `cortex-m7` as their valid CPU type. A new
architecture or board model may require code changes beyond JSON.

The loader sets PC to `entry_address & ~1` and Thumb state from bit 0. For this
Cortex-M image, use the odd reset-vector value `0x080024cd`. For `exit_at` and
`aflPanicAddr`, use the even instruction address shown in disassembly. `patch`
clears bit 0 itself, so an odd Thumb symbol value works there too.

Starting at the reset handler lets the firmware establish SP, copy `.data`,
clear `.bss`, and initialize its runtime. Jumping directly into `main` or a parser
requires you to supply everything that skipped startup would have established.
In triforce-qemu, `entry_address` also sets the AFL forkserver entry marker; verify
that execution reaches it.

`init_state` optionally writes general registers after CPU creation:

```json
{
  "init_state": [
    {"r0": "0x12345678"},
    {"r1": "0xdeadbeef"},
    {"r13": "0x20010000"}
  ]
}
```

Use one register per object: the implementation reads only the first key of
each object. Accepted names are `r0` through `r14` and `pc`, case-insensitively;
use `r13` for SP and `r14` for LR. Aliases such as `sp`, `lr`, and `r15` are not
recognized. Setting `pc` here does not update Thumb state or the AFL entry
marker, so use `entry_address` to select the start location. This facility does
not restore RAM, VTOR, or other special CPU/peripheral state.

## 5. Decide how fuzzing input enters execution

### Concrete input through MMIO

```json
{
  "mmio": [
    {"mmio_start": "0x40000000", "mmio_end": "0x60000000"}
  ]
}
```

MMIO is an area where MCU interacts with outside. When there is a mmio range in a config file, it means that all MMIO read would be fed with fuzzing input or custom input, to either exercise firmware logic or reproduce the same software behavior. So, set up a MMIO region according to where your firmware eats input from peripherals. For the concolic executor, it would symbolize all MMIO read in that region, and make it propagate through execution, deriving constraints and solving as concrete values.


### Input through a hooked driver function

Sometimes the interesting input arrives through a driver call. The STM32
example waits for one key press:

```text
0x08000414: bl     HAL_UART_Receive      ; (huart, sp + 0xb, 1, 100)
0x08000418: cbz    r0, 0x0800041e
...
0x0800041e: ldrb.w r0, [sp, #0xb]        ; the received byte
0x08000422: cmp    r0, #0x73             ; 's'?
0x08000424: beq    0x0800043a
```

Patch the driver with the `uart_recv` hook. It skips `HAL_UART_Receive`, copies
the next input byte straight into the buffer at `sp + 0xb`, and returns 0
(`HAL_OK`):

```json
{"patch": [{"symbol": "HAL_UART_Receive", "hook": "uart_recv"}]}
```

### Symbolic input in the concolic executor

concolic-executor makes every input byte symbolic where it enters, through MMIO
reads and hooks alike. Symbolic byte *k* always means byte *k* of the input
file, so a byte the solver changes reaches the same place when the fuzzer runs
the new input. Nothing needs to be configured. The executor requires
`SYMCC_MEMORY_INPUT=1`, which `symcc_fuzzing_helper` sets.

To see which input bytes MMIO reads take and which ones your hooks take, run
an input with `-d concolic_replay -D replay.log` and read the `input[...]`
lines. [Seeing the tape](hook-api.md#seeing-the-tape) shows an example.

The older `symbolize_at_pc` key has been removed. If your configuration file
still has a `symbolize_at_pc` entry, both engines print an error and exit before
running the firmware. The key made memory symbolic without consuming input, so
solved bytes landed at the wrong input positions. Hook the function that
receives the input instead. [Firmware hooks](hook-api.md) explains why.

### Boot: say where fuzzing should start

Before the STM32 example reads its first key, startup code makes 415 MMIO
reads. Every input has to carry those 1660 bytes, every run repeats that code,
and a mutation there usually breaks boot. The optional `boot` section tells
both engines what a good boot is and where it ends:

```json
"boot": {
  "required": ["init_done"],
  "avoid": ["Error_Handler"],
  "target": "main_loop",
  "input": "boot.bin"
}
```

| Field | Meaning |
| --- | --- |
| `target` | The address at which the firmware has booted. Required. |
| `required` | Addresses a good boot must reach before `target`. Optional list. |
| `avoid` | Addresses that mean boot failed. Optional list. |
| `input` | A file with the bytes that answer MMIO and hook reads during boot. Optional. |

Each address is a `0x…` value or a name from the `symbols` list. It must be the
start of a translation block: a function entry or a branch target. An address
in the middle of a block is never seen.

`input` is not firmware code. A bootloader inside the firmware image still
comes from `flash.file`; put `target` after it.

**Without `input`,** runs start from reset as before, and each run's boot is
judged:

- Reaching an `avoid` address ends the run at once. The fuzzer also reports no
  coverage for it, so AFL++ never keeps an input that fails to boot.
- At `target`, the log says where boot ended on the tape:
  `passed boot at input[1660]: all required addresses reached`.

If every seed reaches an `avoid` address, AFL++ gets no coverage at all and
cannot make progress, so list only addresses that really mean failure.

**With `input`,** boot runs once and fuzzing starts at `target`:

- Until `target`, reads take their bytes from the boot file, as plain values.
  The log shows them as `boot[…]` lines.
- At `target`, the fuzzer starts its fork server, so later runs do not repeat
  boot. The concolic executor starts naming input bytes there.
- The fuzz input then starts at `input[0]`: its first byte is the first byte
  read after boot.

In a 90-second test with the STM32 example, the fuzzer ran 449 inputs per
second with `input` and 131 without.

A boot file that does not fit stops the engine at startup with exit code 1:

```text
boot: cannot read /path/boot.bin, or it is empty
boot: boot.bin reached avoid address 0x08000b40
boot: boot.bin reached the boot target without required address 0x08004d50
boot: boot.bin (1200 bytes) ran out before the boot target
boot: boot.bin ended the run at 0x08000b40 before the boot target
boot: boot.bin did not reach the boot target 0x080021e8 after 10000000 blocks; is that address the start of a block?
```

With empty `required` and `avoid` lists, any file that reaches `target`
passes. Bytes left in the file at `target` are ignored.

AFL++ hides these messages and only reports a failed fork server handshake.
Check a configuration first by running the fuzzer engine once on its own:

```sh
./triforce-qemu/build/qemu-system-arm -M rehost-fuzzing -display none \
  -kernel fw-example/stm32h7s78-dk/aflConfigurationBoot.json \
  -aflFile seed -d afl_fuzzing_log -D boot.log
grep '^boot: ' boot.log
```

```text
boot: boot.bin passed boot (target 0x080003ee) after 415 reads, 1660 bytes used
```

To make a boot file, run an input that boots without `input` in the
configuration, read *k* from its `passed boot at input[k]` line, and keep the
first *k* bytes: `head -c 1660 good-input > boot.bin`.

Fuzz inputs no longer contain boot bytes. Seeds must be inputs for the code
after boot (`tail -c +1661 good-input > seed`), and a queue from a campaign
without `input` cannot be reused: start a new output directory.

`fw-example/stm32h7s78-dk/aflConfigurationBoot.json` is the STM32 example with
this section, and `tests/check_boot_section.py` checks it in both engines.

## 6. Choose hooks, normal stops, and crashes

### Bypass functions with `patch`

A patch entry says *where* to intercept and *which hook* to run there:

| Field | Meaning |
| --- | --- |
| `addr` | Function entry address. The hook runs when a translation block starts here. |
| `symbol` | Instead of `addr`: a name looked up in the `symbols` list. |
| `hook` | Name of a hook: one compiled into both engines, or a Python hook from `hook_files`. `name` is accepted as an older spelling. |
| `ret` | Optional. Return value set after the hook runs, for callers that check it. |

```json
{
  "symbols": "stm32h7s78-dk.syms",
  "patch": [
    {"addr": "0x08002648", "hook": "HAL_Delay"},
    {"addr": "0x080002c8", "hook": "uart_printf"},
    {"symbol": "HAL_UART_Receive", "hook": "uart_recv"}
  ]
}
```

When execution reaches `0x08002648`, the runtime runs the `HAL_Delay` hook and
then returns to the caller (PC := LR, with bit 0 cleared in Thumb mode). The
firmware function's body never runs, and its bytes are not changed.

`symbols` is optional. It names a symbol-list file next to this JSON file (or an
absolute path), or gives the names inline as `{"HAL_UART_Receive": "0x08004d50"}`.
The file holds one `address [type] name` per line, which is what `nm` prints:

```text
# Lines picked from: arm-none-eabi-nm stm32h7s78-dk.elf
08002648 W HAL_Delay
08004d50 T HAL_UART_Receive
```

For a stripped image, write the same lines from the names you gave functions
in your disassembler. The list only feeds `symbol` fields, and the firmware
image itself is never searched.

The supplied hooks are:

| Hook | Behavior |
| --- | --- |
| `stub` | Does nothing, so the function is skipped. Add `ret` when callers use its result. |
| `HAL_Delay` | Skips the delay. It does not advance the firmware's tick counter. |
| `uart_recv` | For `(handle, buffer, length, timeout)`: fills the buffer with the next `length` input bytes and returns 0. |
| `uart_printf` | Reads a format string through R0 and up to three values through R1–R3, then prints on the host. It is not a complete `printf`. |

Mistakes stop both engines at startup, before any input is used:

```text
qemu-system-arm: patch[1]: unknown hook "printf"; registered hooks: HAL_Delay, stub, uart_printf, uart_recv
qemu-system-arm: patch[2]: symbol "HAL_UART_Recieve" is not in the symbol list
```

To write a new hook, see [Firmware hooks](hook-api.md). C hooks live in the
shared `hooks` submodule, so one hook serves both engines. Python hooks live in
`.py` files that `hook_files` lists, next to the configuration (or as absolute
paths). Both engines import them at startup, and nothing is rebuilt:

```json
{
  "hook_files": ["hooks.py"],
  "patch": [{"symbol": "HAL_UART_Receive", "hook": "hal_uart_receive"}]
}
```

Both examples have an `aflConfigurationPython.json` with their hooks written in
Python. The JSON itself holds no code. Prefer function-entry addresses, where
LR holds the return address.

### Add stop points to speed up a fuzzing campaign

```json
{
  "exit_at": [{"addr": "0x08000b40", "name": "Error_Handler"}],
  "aflPanicAddr": "0x080021ea"
}
```

`exit_at` terminates normally with status 0. Its `name` is a label, not a hook
lookup, but it must be **present** and **nonempty** for the current lookup to trigger (on the logging purpose).


`aflPanicAddr` identifies one panic location. Here it points into the
`HardFault_Handler` infinite loop:

```text
0x080021e8: b 0x080021ea
0x080021ea: b 0x080021ea
```

triforce-qemu's panic helper exits with code 32; its custom forkserver forwards a
shifted child status to AFL. concolic-executor logs the panic and exits with code
1. Check the panic log and confirm AFL actually records a known crashing input;
the replay exit code alone is not a crash oracle.

Patches, exits, and the panic check run at translation-block boundaries. A
function entry or loop target is a better choice than an arbitrary instruction
in the middle of a block. Confirm the address appears as an executed block
entry in the trace.

The example also contains `aflDmesgAddr`. triforce-qemu parses it, but its logging
interception call is commented out; concolic-executor does not parse it. It is not
needed for a new configuration, and setting it does not enable firmware logs.

## 7. Set up the interrupt firing strategy

```json
{"interrupt_firing": {"mode": "round_robin", "frequency": "0x200"}}
```

The runtime periodically marks an enabled NVIC exception pending, rotating
through an enabled-vector snapshot that includes SysTick. `frequency` is a
positive string-valued interval in the execution loop's `bb_cnt` counter. The
example's `0x200` is 512 counter increments; it is not 512 Hz, milliseconds, or
CPU instructions. Actual delivery still depends on the CPU/NVIC state.

Omitting `interrupt_firing` disables this synthetic scheduler. If the object is
present, `mode` is required and `frequency` defaults to `0x200`. Never use zero:
the execution loop uses it as a modulo divisor. 

The **mode** accepts `fuzzed` and `specified`, which randomly fires an activated interrupt signal and a specific one, respectively.

Enable this after identifying why the firmware needs interrupts, and inspect
the `enabled_irq` and `firing irq` log entries. The current scheduler's empty
enabled list returns vector 0, so do not assume it safely waits until firmware
has enabled an interrupt. A polling-only target may be easier to bring up with
this field omitted; interrupt-dependent firmware needs its state and schedule
validated.

## 8. Assemble the complete configuration

Save this as `runs/stm32h7s78/aflConfiguration.json`, beside the extracted binary
and a copy of `stm32h7s78-dk.syms`. It reproduces the checked-in example with
normalized address spelling:

```json
{
  "ram": [
    {"name": "SRAM", "addr": "0x24000000", "size": "0x20000"},
    {"name": "DTCM", "addr": "0x20000000", "size": "0x20000"}
  ],
  "flash": [
    {
      "addr": "0x08000000",
      "size": "0x20000",
      "alias_at": "0x0",
      "name": "code flash#0",
      "file": "stm32h7s78-dk.bin"
    }
  ],
  "mmio": [
    {"mmio_start": "0x40000000", "mmio_end": "0x60000000"}
  ],
  "symbols": "stm32h7s78-dk.syms",
  "patch": [
    {"addr": "0x08002648", "hook": "HAL_Delay"},
    {"addr": "0x080002c8", "hook": "uart_printf"},
    {"symbol": "HAL_UART_Receive", "hook": "uart_recv"}
  ],
  "aflPanicAddr": "0x080021ea",
  "aflDmesgAddr": "0x080021ea",
  "entry_address": "0x080024cd",
  "exit_at": [
    {"addr": "0x08000b40", "name": "Error_Handler"}
  ],
  "interrupt_firing": {"mode": "round_robin", "frequency": "0x200"},
  "cpu_model": "cortex-m7"
}
```

For a new target, replace each address from its own load map/disassembly, choose
the intended input strategy, and choose stops according to its bug criteria.
Keep `aflDmesgAddr` only if retaining compatibility with an existing file; it has
no active effect in the revisions inspected here.

JSON has no comments or bare hexadecimal literals. Most numeric fields above
must be strings because the parser reads `QString` values with base-0
conversion. The exceptions discussed earlier are `num_irq`, `file_offset`, and
`file_bytes`, which are JSON integers. Prefer the `0x` prefix for string-valued
numbers and avoid ambiguous leading zeros.


## 9. Start AFL and the concolic helper

After the checks above, start AFL from the repository root using a fresh output
directory:

```sh
./AFLplusplus/afl-fuzz \
  -M fuzzer01 \
  -i runs/stm32h7s78/input \
  -o runs/stm32h7s78/afl-output \
  -t 2000 -- \
  ./triforce-qemu/build/qemu-system-arm \
  -M rehost-fuzzing -display none \
  -kernel runs/stm32h7s78/aflConfiguration.json \
  -aflFile @@
```

In a second terminal, from the same repository root:

```sh
./build/tools/bin/symcc_fuzzing_helper \
  -v -o runs/stm32h7s78/afl-output \
  -a fuzzer01 -n symqemu -- \
  ./concolic-executor/build/qemu-system-arm \
  -M concolic-execution -display none \
  -kernel runs/stm32h7s78/aflConfiguration.json \
  -replayFile @@
```

Both commands use the same resolved JSON. `@@` is the testcase placeholder;
`-aflFile` and `-replayFile` select the concrete input for their respective
engines. The helper sets the symbolic backend's memory-input and output-directory
environment variables for its replay process.


