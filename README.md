# azrael-patcher

Control fixes for the GOG release of *Azrael's Tear* (`GAME/AZRAEL/R.EXE`,
SHA-256 `8ee00be0…9eff`). No dependencies, just Python 3.

```sh
python3 azrael_patch.py "…/GAME/AZRAEL/R.EXE"             # WASD (turn) + normal mouse look
python3 azrael_patch.py "…/GAME/AZRAEL/R.EXE" --strafe    # A/D sidestep instead of turning
python3 azrael_patch.py "…/GAME/AZRAEL/R.EXE" --keys ESDF # other keys (physical positions)
python3 azrael_patch.py "…/GAME/AZRAEL/R.EXE" --restore   # put the original back
```

The first run saves `R.EXE.orig`. Every later run patches that pristine copy,
so changing options is safe. Each patch site is checked byte for byte first,
so the patcher refuses to run on an unexpected binary.

## What it does

### 1. WASD movement
`R.EXE` is a Watcom/DOS4GW LE executable. Its keyboard ISR (`0x3603d`) builds an
event record: `+5` down/up, `+6` ASCII (from its own UK table), `+7` scancode.
The record goes to a key-down dispatcher (`0x12b88`) and a key-up dispatcher
(`0x1374c`). The arrows are handled by scancode and set/clear the movement flags
`[0x14721e/20/22/24]`.

The patch adds two hooks that jump into a code cave in the zero padding at the
end of the code object (whose virtual size grows to match):

* **Key-down**: the hook sits *after* the text-entry branch. Typing names still
  produces letters. Everywhere else a W/A/S/D event is rewritten into the
  matching arrow event, so it behaves exactly like the arrows (Shift to run,
  W/S also scroll conversation choices). The hook leaves keys alone in the one
  modal state (`[0x1525a0]`) that special-cases `s`. That flag's relocated
  address is read position-independently from an existing instruction, so no
  new fixup records are needed.
* **Key-up**: the same rewrite, so releasing the key stops you, whatever the
  Shift state was when you pressed it.

Matching is by scancode, so it is about physical key positions, not layout.

`--strafe` maps A/D onto the game's undocumented sidestep keys `,` and `.`.

### 2. Mouse look
The game has an *invert vertical mouse* flag (`[0x1471da]`). It is toggled by
the undocumented **F10** key and defaults to inverted. The patch sets its initial
value to "normal". F10 still toggles it while you play. Horizontal look was
never inverted.

## Other undocumented keys found
`F10` toggles mouse-Y inversion, `,`/`.` strafe, CapsLock toggles `[0x1471d8]`.
`r`, `s` and `#` are debug keys gated behind a debug flag.
