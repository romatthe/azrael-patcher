# azrael-patcher

Control fixes for the GOG release of *Azrael's Tear* (`GAME/AZRAEL/R.EXE`,
SHA-256 `8ee00be0…9eff`). No dependencies, just Python 3.

```sh
python3 azrael_patch.py "…/Azrael's Tear" --controls          # WASD + Q/E strafe, Tab = centre view,
                                                              # F10 = load/save box, non-inverted mouse look
python3 azrael_patch.py "…/Azrael's Tear" --controls ESDFWR   # ESDF + W/R strafe
python3 azrael_patch.py "…/Azrael's Tear" --controls WASD     # no extra strafe keys
python3 azrael_patch.py "…/Azrael's Tear" --controls --strafe # A/D sidestep instead of turning
python3 azrael_patch.py "…/Azrael's Tear" --midi              # General MIDI music
python3 azrael_patch.py "…/Azrael's Tear" --fm                # back to Sound Blaster FM music
python3 azrael_patch.py "…/Azrael's Tear" --restore           # put the originals back
python3 azrael_patch.py "…/Azrael's Tear"                     # no action: prints help
```

The path can be the GOG install directory, its `GAME/AZRAEL` folder, or
`R.EXE` itself, and file names are matched case-insensitively. Nothing changes
unless you ask: `--controls` only touches `R.EXE`, and `--midi`/`--fm` only touch
`MDI.INI`, so you can run them separately or together. The first change to
each file saves a `.orig` copy. `--controls` always patches a fresh copy of the
original `R.EXE`, so changing key options is safe. Each patch site is checked
byte for byte first, so the patcher refuses to run on an unexpected binary.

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

`--controls` takes 4 or 6 letters: forward, left, back, right, and optionally
strafe left and strafe right (default `WASDQE`). The strafe keys are rewritten
into the game's undocumented sidestep keys `,` and `.`. `--strafe` makes the
left/right movement keys sidestep as well.

If Q is used as a movement key, **F10** takes over Q's old job of opening the
load/save/options box: an F10 press is rewritten into a `q` press. F10's
original job, toggling mouse inversion, isn't needed once the mouse fix below
is applied (and `--controls` always applies it).

**Tab** is rewritten into **Home**, so it centres the view. Home and keypad 7
keep working. Tab isn't otherwise used by the game, and it can't be typed into
save names (text entry only accepts characters from 0x20 upwards).

### 2. Mouse look
The game has an *invert vertical mouse* flag (`[0x1471da]`). It is toggled by
the undocumented **F10** key and defaults to inverted. The patch sets its initial
value to "normal". F10 still toggles it while you play. Horizontal look was
never inverted.

### 3. Music: `--midi` / `--fm`
Music is configured in `MDI.INI` next to `R.EXE`, a plain-text Miles Sound
System config that `SETSOUND.EXE` writes. Sound effects are configured in
`DIG.INI`, which the patcher doesn't touch. `R.EXE` (routine `0x1ef9b`) reads
the `DRIVER` value with a case-sensitive compare. If the driver is
`MPU401.MDI`, `SBAWE32.MDI`, `ULTRA.MDI` or `SNDSCAPE.MDI`, the game loads its
General MIDI soundtrack (`awemyst.xmi`, `cathedrl.xmi`, …). Otherwise it loads
the `*_fm.xmi` FM arrangements. So the MT-32 driver (`MT32MPU.MDI`) would get
the FM arrangements, played with an instrument map that doesn't fit, and isn't
offered.

`--midi` writes `MPU401.MDI` on port 330h (`--midi-port` to change it).
`--fm` writes back the stock GOG setup (Sound Blaster FM, `SBPRO2.MDI`). The
first change saves `MDI.INI.orig`, and `--restore` puts it back. In DOSBox you
need `mpu401=intelligent` (GOG's default) and a `mididevice` pointing at a
General MIDI synth, e.g. FluidSynth with a GM soundfont or a hardware synth.
An MT-32 emulator such as Munt won't sound right, for the reason above.

Verified by routing DOSBox's MIDI output to `aseqdump`: the game sends GM
program changes and notes over the MPU-401, in the intro and in-game.

## Complete key map (from disassembly of R.EXE)

Keys reach the game through one ISR → event queue. The only consumers are the
key-down dispatcher `0x12b88`, the key-up dispatcher `0x1374c`, the movie
player (any key skips), and the Shift state read directly by the movement code.
The game uses its own UK-layout scancode table, so `Shift+2` is `"`, `Shift+3`
is `£`, and the key next to Enter is `#`. Keypad and grey keys produce the same
codes as their main-block equivalents.

**3D view** (* = undocumented)

| Key | Action |
|---|---|
| Up / Down (keypad 8 / 2) | walk forward / back (hold) |
| Left / Right (keypad 4 / 6) | turn (hold) |
| Shift (held) | run |
| CapsLock* | toggle always-run |
| `,` `<` / `.` `>`* (also keypad `.` and grey Delete) | strafe left / right (hold) |
| PgUp / PgDn (keypad 9 / 3) | look up / down |
| Home (keypad 7) | centre view |
| `X` | lock vertical view ("helmet lock") |
| `Y` | toggle azimuth indicator |
| Space | toggle combat mode (MS7 sniper sight) |
| `M` | map (not in combat mode) |
| `H`, `P`*, `/`*, `?`*, F1* | help (not in combat mode) |
| `1` `2` `3` (or `!` `"` `£`) | HUD resolution; turns auto-res off |
| `4` (or `$`) | toggle auto-resolution |
| `5` (or `%`) | toggle auto-HUD (text fades out) |
| `-`* (also keypad `-`) | toggle a smaller 3D viewport (32 px less each way) |
| `Q` | open the load/save/options box (HUD button 5) |
| F10* | toggle vertical mouse inversion |

(These are the unpatched bindings. With the default patch, Q and E strafe, Tab
centres the view, and F10 opens the load/save/options box.)

**Other contexts**

| Context | Keys |
|---|---|
| Conversation, choosing | Up / Down select, Enter answers; `1`–`3` still work; everything else ignored |
| Conversation, NPC talking | ESC skips the response |
| In-game cutscene/animation | ESC skips |
| Typing a save name | printable characters (max 20), Backspace, Enter confirms |
| Load/save box, slot selected | Enter confirms |
| Map/help overlay open | only the map/help keys (to close it) |
| Movies (intro etc.) | any key skips |

**Debug keys** (only work if the debug flag `[0x152afc]` is set, which it never is):
`s` saves `screen%d.pcx`, `r` starts typing a room number to jump to, `#`
toggles `[0x1523e2]`, and with debug on `Q` sets an immediate-quit flag
instead of opening the box.

Not bound to anything: all other letters (including `W A S D`), `0`, `6`–`9`,
`=`, `[` `]` `;` `'` `` ` `` `\`, Tab, Ctrl, Alt, F2–F9, F11, F12, Insert, End.

## License

The patcher is MIT licensed (see `LICENSE`). It contains no game code or data;
you need your own copy of *Azrael's Tear*.
