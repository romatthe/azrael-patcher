#!/usr/bin/env python3
"""
Control patcher for Azrael's Tear (GOG release, R.EXE, DOS/4GW LE executable).

Nothing is changed unless you ask for it: --controls patches R.EXE
(sections 1 and 2), --midi / --fm rewrite MDI.INI (section 3). The two are
independent; each leaves the other file alone.

  1. WASD movement: W/A/S/D are rewritten into Up/Left/Down/Right arrow key
     events inside the game's own key dispatcher, *after* text entry has been
     handled. So they behave exactly like the arrow keys everywhere (walking,
     turning, Shift to run, W/S scrolling conversation choices) while typing
     names still produces ordinary letters.
     Two more keys (default Q/E) are rewritten into the game's built-in but
     undocumented sidestep keys ',' and '.'. With --strafe, A/D sidestep
     instead of turning. --controls takes the letters to use: 4 (move/turn)
     or 6 (plus strafe left/right), default WASDQE, e.g. ESDFWR.
     Tab is rewritten into Home (centre view), which is easier to reach.
     When Q is taken for movement, F10 takes over Q's old job of opening the
     load/save/options box (F10 is otherwise the mouse-inversion toggle, which
     the mouse fix below makes unnecessary).
  2. Mouse look: the game already has an "invert vertical mouse" flag,
     toggled by the undocumented F10 key, which defaults to *inverted*.
     This patch flips the default so mouse look is non-inverted. F10 still
     toggles it at runtime unless F10 was repurposed (see above).

  3. Music (--midi / --fm): rewrites MDI.INI, the Miles Sound System music
     config that SETSOUND.EXE writes, to use the General MIDI driver
     (MPU401.MDI) on an MPU-401 port (default 330h, DOSBox's default). R.EXE
     plays its General MIDI soundtrack only when the DRIVER line is exactly
     MPU401.MDI (or one of the AWE32/GUS/SoundScape drivers); otherwise it
     plays the *_FM.XMI arrangements. --fm switches back to the stock Sound
     Blaster FM setup.

Usage (PATH = install directory, its GAME/AZRAEL folder, or R.EXE):
  azrael_patch.py PATH --controls            WASD + Q/E strafe, F10 = load/save
                                             box, non-inverted mouse look
  azrael_patch.py PATH --controls ESDFWR     ESDF + W/R strafe
  azrael_patch.py PATH --controls WASD       no extra strafe keys
  azrael_patch.py PATH --controls --strafe   A/D sidestep instead of turning
  azrael_patch.py PATH --midi                General MIDI music (MPU-401, 330h)
  azrael_patch.py PATH --fm                  stock Sound Blaster FM music
  azrael_patch.py PATH --restore             put the original files back

Originals are kept as R.EXE.orig / MDI.INI.orig. --controls always patches a
fresh copy of the original, so you can change key options freely.
"""
import argparse
import os
import shutil
import struct


# ---------------------------------------------------------------------------
# Addresses (linear addresses as linked: code object @0x10000, data @0x140000)
# ---------------------------------------------------------------------------
# Key-down dispatcher (0x12b88): after the text-entry branch it reaches 0x12cf4.
KD_JE_SITE = 0x12cdd          # je 0x12cf4             (0f 84 11 00 00 00)
KD_FALL_SITE = 0x12ce8        # sar eax,10h / cmp eax,-1 / jne 0x12dcf (12 bytes)
KD_TEXT_ENTRY = 0x12dcf       # text-entry handler
KD_CONTINUE = 0x12cf4         # rest of the key-down dispatcher
KD_SAVEBOX_FLAG_OPERAND = 0x12bf3  # disp32 of "cmp word [0x1525a0],0" (fixed up)

# Key-up dispatcher (0x1374c): "mov edx,eax / mov al,[eax+6] / cmp al,2eh ..."
KU_SITE = 0x13751             # 89 c2 8a 40 06
KU_CONTINUE = 0x13756

# "invert vertical mouse" flag (word); 0 = inverted (default), 1 = normal
MOUSE_INVERT_FLAG = 0x1471da

CAVE_VA = 0x132980            # zero slack at the end of the code object

EXPECTED = {
    KD_JE_SITE: bytes.fromhex('0f8411000000'),
    KD_FALL_SITE: bytes.fromhex('c1f81083f8ff0f85db000000'),
    KU_SITE: bytes.fromhex('89c28a4006'),
    MOUSE_INVERT_FLAG: bytes.fromhex('0000'),
    0x12bf0: bytes.fromhex('66833d'),        # cmp word [imm32], 0 (opcode part)
    0x13756: bytes.fromhex('3c2e'),          # cmp al, 2eh
    0x12cf4: bytes.fromhex('66833d'),        # cmp word [0x152904], 0
}

# Set-1 scancodes for letter keys (physical position, US QWERTY labels)
SCANCODES = dict(zip('qwertyuiop', range(0x10, 0x1a)))
SCANCODES.update(zip('asdfghjkl', range(0x1e, 0x27)))
SCANCODES.update(zip('zxcvbnm', range(0x2c, 0x33)))

# Letters the game itself uses in the 3D view (would be shadowed by a remap)
GAME_LETTERS = {'h': 'help', 'm': 'map', 'p': 'help', 'q': 'load/save box',
                'x': 'lock vertical view', 'y': 'toggle option'}

# Targets: (ascii, scancode) of the event the key is rewritten into
UP, DOWN, LEFT, RIGHT = (0, 0x48), (0, 0x50), (0, 0x4b), (0, 0x4d)
STRAFE_L, STRAFE_R = (ord(','), 0x33), (ord('.'), 0x34)
KEY_Q = (ord('q'), 0x10)        # opens the load/save/options box
SC_F10 = 0x44
HOME = (0, 0x47)                # centre view (also keypad 7)
SC_TAB = 0x0f


# ---------------------------------------------------------------------------
# Minimal LE reader: just enough to map linear addresses to file offsets.
# ---------------------------------------------------------------------------
class LE:
    def __init__(self, data):
        self.data = data
        self.mz = self.hdr = None
        pos = data.find(b'MZ')
        while pos != -1:
            p = struct.unpack_from('<I', data, pos + 0x3c)[0] if pos + 0x40 <= len(data) else 0
            if data[pos + p:pos + p + 4] == b'LE\0\0':
                self.mz, self.hdr = pos, pos + p
                break
            pos = data.find(b'MZ', pos + 1)
        if self.hdr is None:
            raise ValueError('no LE executable found (is this R.EXE?)')
        u = lambda o: struct.unpack_from('<I', data, self.hdr + o)[0]
        self.page_size = u(0x28)
        npages = u(0x14)
        self.objtab = self.hdr + u(0x40)
        nobj = u(0x44)
        pagetab = self.hdr + u(0x48)
        datapages = self.mz + u(0x80)   # relative to the embedded MZ in bound exes
        self.objs = []
        for i in range(nobj):
            vsize, base, flags, pidx, pcnt, _ = struct.unpack_from('<6I', data, self.objtab + 24 * i)
            self.objs.append(dict(vsize=vsize, base=base, pidx=pidx, pcnt=pcnt))
        self.pages = []
        for i in range(npages):
            b = data[pagetab + 4 * i:pagetab + 4 * i + 3]
            self.pages.append(datapages + (((b[0] << 16) | (b[1] << 8) | b[2]) - 1) * self.page_size)

    def off(self, va):
        for o in self.objs:
            rel = va - o['base']
            if 0 <= rel < o['pcnt'] * self.page_size:
                return self.pages[o['pidx'] - 1 + rel // self.page_size] + rel % self.page_size
        raise ValueError('address %#x not file-backed' % va)


# ---------------------------------------------------------------------------
# Tiny x86 encoder for the few instructions we need
# ---------------------------------------------------------------------------
class Asm:
    def __init__(self, va):
        self.va, self.buf = va, bytearray()

    @property
    def pc(self):
        return self.va + len(self.buf)

    def raw(self, b):
        self.buf += b

    def _rel32(self, opcode, target):
        end = self.pc + len(opcode) + 4
        self.buf += opcode + struct.pack('<i', target - end)

    def jmp(self, target): self._rel32(b'\xe9', target)
    def jne(self, target): self._rel32(b'\x0f\x85', target)
    def je(self, target): self._rel32(b'\x0f\x84', target)


def emit_remap(a, base_modrm, mapping, done):
    """For each (src_scancode -> (ascii, scancode)): if word [reg+7]==src,
    rewrite byte [reg+6] and word [reg+7], then jump to `done`.
    base_modrm: 0x43 for [ebx+disp8], 0x40 for [eax+disp8]."""
    for src, (asc, sc) in mapping:
        a.raw(bytes([0x66, 0x83, 0x78 | (base_modrm & 7), 0x07, src]))  # cmp word [r+7], src
        a.raw(b'\x75\x0f')                                             # jne next (+15)
        a.raw(bytes([0xc6, base_modrm, 0x06, asc]))                    # mov byte [r+6], asc
        a.raw(bytes([0x66, 0xc7, base_modrm, 0x07]) + struct.pack('<H', sc))  # mov word [r+7], sc
        a.jmp(done)                                                    # 5 bytes


def build(data, mapping, wasd, mouse):
    le = LE(data)
    out = bytearray(data)

    for va, exp in EXPECTED.items():
        o = le.off(va)
        got = bytes(data[o:o + len(exp)])
        if got != exp:
            raise SystemExit('unexpected bytes at %#x (file %#x): %s, expected %s\n'
                             'This does not look like the unmodified GOG R.EXE.'
                             % (va, o, got.hex(), exp.hex()))

    def put(va, b):
        o = le.off(va)
        out[o:o + len(b)] = b

    if wasd:
        a = Asm(CAVE_VA)
        # --- cave A: replacement for the fall-through at KD_FALL_SITE
        cave_a = a.pc
        a.raw(b'\xc1\xf8\x10')             # sar eax, 10h
        a.raw(b'\x83\xf8\xff')             # cmp eax, -1
        a.jne(KD_TEXT_ENTRY)               # jne text entry  (original jne)
        # --- cave B: key-down remap (ebx = event record)
        cave_b = a.pc
        a.raw(b'\x51')                     # push ecx
        a.raw(b'\xe8\x00\x00\x00\x00')     # call $+5
        pic = a.pc
        a.raw(b'\x59')                     # pop ecx          ; ecx = runtime addr of `pic`
        a.raw(b'\x8b\x89' + struct.pack('<i', KD_SAVEBOX_FLAG_OPERAND - pic))  # mov ecx,[ecx+d] ; &flag
        a.raw(b'\x66\x83\x39\x00')         # cmp word [ecx], 0
        a.raw(b'\x59')                     # pop ecx
        a.jne(KD_CONTINUE)                 # special mode -> leave key untouched
        emit_remap(a, 0x43, mapping, KD_CONTINUE)
        a.jmp(KD_CONTINUE)
        # --- cave C: key-up remap (eax = event record)
        cave_c = a.pc
        a.raw(b'\x89\xc2')                 # mov edx, eax     (displaced)
        tail = None
        # remap entries jump to the tail; compute tail address after sizing
        entry_len = 5 + 2 + 4 + 6 + 5
        tail = a.pc + entry_len * len(mapping)
        emit_remap(a, 0x40, mapping, tail)
        assert a.pc == tail
        a.raw(b'\x8a\x40\x06')             # mov al, [eax+6]  (displaced)
        a.jmp(KU_CONTINUE)

        code = bytes(a.buf)
        code_obj = le.objs[0]
        cave_end = CAVE_VA + len(code)
        if cave_end > code_obj['base'] + code_obj['pcnt'] * le.page_size:
            raise SystemExit('code cave too small')
        o = le.off(CAVE_VA)
        if any(data[o:o + len(code)]):
            raise SystemExit('code cave is not empty')
        put(CAVE_VA, code)

        # hooks
        h = Asm(KD_JE_SITE); h.je(cave_b); put(KD_JE_SITE, bytes(h.buf))
        h = Asm(KD_FALL_SITE); h.jmp(cave_a); h.raw(b'\x90' * 7); put(KD_FALL_SITE, bytes(h.buf))
        h = Asm(KU_SITE); h.jmp(cave_c); put(KU_SITE, bytes(h.buf))

        # grow the code object's virtual size so the cave is formally inside it
        need = cave_end - code_obj['base']
        if need > code_obj['vsize']:
            struct.pack_into('<I', out, le.objtab + 0, need)

    if mouse:
        put(MOUSE_INVERT_FLAG, b'\x01\x00')

    return bytes(out)


INI_HEADER = ';\r\n;Miles Design Audio Interface Library V3.02 of 18-Jan-95\r\n;\r\n\r\n'


def mdi_ini(device, driver, port):
    lines = [('DEVICE', device), ('DRIVER', driver), ('IO_ADDR', port),
             ('IRQ', '-1'), ('DMA_8_BIT', '-1'), ('DMA_16_BIT', '-1')]
    return (INI_HEADER + ''.join('%-12s%s\r\n' % kv for kv in lines)).encode('ascii')


MDI_GM = lambda port: mdi_ini('General MIDI (Roland MPU-401 interface or 100% compatible)',
                              'MPU401.MDI', port)
MDI_FM = mdi_ini('Creative Labs Sound Blaster(TM) 16', 'SBPRO2.MDI', '220h')  # GOG default


def ci(directory, name):
    """Path to `name` in `directory`, matching case-insensitively if it exists."""
    try:
        for entry in os.listdir(directory):
            if entry.lower() == name.lower():
                return os.path.join(directory, entry)
    except OSError:
        pass
    return os.path.join(directory, name)


def find_game_dir(path):
    """Accept the GOG install root, the game directory, or R.EXE itself."""
    if os.path.isfile(path):
        return os.path.dirname(os.path.abspath(path))
    if os.path.isdir(path):
        for d in (path, ci(ci(path, 'GAME'), 'AZRAEL')):
            if os.path.isfile(ci(d, 'R.EXE')):
                return os.path.abspath(d)
    raise SystemExit('could not find R.EXE in %s (give the install directory, '
                     'its GAME/AZRAEL folder, or R.EXE itself)' % path)


def write_mdi(ini, content):
    if os.path.exists(ini) and not os.path.exists(ini + '.orig'):
        shutil.copyfile(ini, ini + '.orig')
        print('backup written to', ini + '.orig')
    with open(ini, 'wb') as f:
        f.write(content)
    return ini


DEFAULT_KEYS = 'WASDQE'


def parse_keys(value):
    keys = value.lower()
    if (len(keys) in (4, 6) and all(k in SCANCODES for k in keys)
            and len(set(keys)) == len(keys)):
        return keys
    return None


def build_mapping(keys, strafe):
    sc = [SCANCODES[k] for k in keys]
    mapping = [(sc[0], UP), (sc[2], DOWN),
               (sc[1], STRAFE_L if strafe else LEFT),
               (sc[3], STRAFE_R if strafe else RIGHT)]
    if len(sc) == 6:
        mapping += [(sc[4], STRAFE_L), (sc[5], STRAFE_R)]
    if 'q' in keys:            # Q's job (load/save box) moves to F10
        mapping.append((SC_F10, KEY_Q))
    mapping.append((SC_TAB, HOME))   # Tab centres the view, like Home
    return mapping


def main():
    ap = argparse.ArgumentParser(
        usage='%(prog)s PATH [--controls [KEYS] [--strafe]] [--midi [--midi-port PORT] | --fm]\n'
              '       %(prog)s PATH --restore',
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('path', nargs='?',
                    help="Azrael's Tear install directory (or its GAME/AZRAEL folder, or R.EXE)")
    ap.add_argument('--controls', nargs='?', const=DEFAULT_KEYS, metavar='KEYS',
                    help='patch the controls into R.EXE: KEYS = forward/left/back/right'
                         '[/strafe-left/strafe-right] (4 or 6 letters, physical key '
                         'positions, US labels; default %s), plus non-inverted mouse look'
                         % DEFAULT_KEYS)
    ap.add_argument('--strafe', action='store_true',
                    help='with --controls: left/right keys sidestep instead of turning')
    ap.add_argument('--force', action='store_true',
                    help='with --controls: allow keys the game already uses')
    music = ap.add_mutually_exclusive_group()
    music.add_argument('--midi', action='store_true',
                       help='configure General MIDI music (MPU-401) in MDI.INI')
    music.add_argument('--fm', action='store_true',
                       help='configure the stock Sound Blaster FM music in MDI.INI')
    ap.add_argument('--midi-port', metavar='PORT',
                    help='with --midi: MPU-401 I/O port, hex (default 330)')
    ap.add_argument('--restore', action='store_true',
                    help='restore the original R.EXE and MDI.INI')
    args = ap.parse_args()

    # "--controls PATH" (option before path): the path ends up as the KEYS value
    if args.path is None and args.controls and os.path.exists(args.controls):
        args.path, args.controls = args.controls, DEFAULT_KEYS

    if args.restore and (args.controls is not None or args.midi or args.fm):
        ap.error('--restore cannot be combined with other actions')
    if (args.strafe or args.force) and args.controls is None:
        ap.error('--strafe and --force only make sense with --controls')
    if args.midi_port is not None and not args.midi:
        ap.error('--midi-port only makes sense with --midi')
    actions = args.controls is not None or args.midi or args.fm or args.restore
    if args.path is None or not actions:
        ap.print_help()
        raise SystemExit(1)

    game_dir = find_game_dir(args.path)
    exe = ci(game_dir, 'R.EXE')
    ini = ci(game_dir, 'MDI.INI')
    backup = exe + '.orig'

    if args.restore:
        restored = False
        for f in (exe, ini):
            if os.path.exists(f + '.orig'):
                shutil.copyfile(f + '.orig', f)
                print('restored', f)
                restored = True
        if not restored:
            raise SystemExit('nothing to restore: no backups in %s' % game_dir)
        return

    # validate everything before writing anything
    port = None
    if args.midi:
        try:
            port = int((args.midi_port or '330').lower().rstrip('h'), 16)
        except ValueError:
            port = -1
        if not 0x200 <= port <= 0x3ff:
            raise SystemExit('--midi-port must be a hex I/O port such as 330')

    patched = None
    if args.controls is not None:
        keys = parse_keys(args.controls)
        if keys is None:
            raise SystemExit('--controls needs 4 or 6 distinct letters, e.g. WASDQE or ESDFWR')
        clash = [k for k in keys if k in GAME_LETTERS and k != 'q']
        if clash and not args.force:
            raise SystemExit('key(s) %s are used by the game (%s); use --force to override'
                             % (', '.join(clash), ', '.join(GAME_LETTERS[k] for k in clash)))
        source = backup if os.path.exists(backup) else exe
        patched = build(open(source, 'rb').read(), build_mapping(keys, args.strafe), True, True)

    done = []
    if patched is not None:
        if not os.path.exists(backup):
            shutil.copyfile(exe, backup)
            print('backup written to', backup)
        with open(exe, 'wb') as f:
            f.write(patched)
        k = keys.upper()
        done.append('%s movement (%s %s)' % (k[:4], k[1] + k[3], 'strafe' if args.strafe else 'turn'))
        if len(k) == 6:
            done.append('%s strafe' % k[4:])
        if 'q' in keys:
            done.append('F10 opens the load/save box')
        done.append('Tab centres the view')
        done.append('non-inverted mouse look' + ('' if 'q' in keys else ' (F10 toggles)'))
    if port is not None:
        write_mdi(ini, MDI_GM('%xh' % port))
        done.append('General MIDI music on port %xh' % port)
    elif args.fm:
        write_mdi(ini, MDI_FM)
        done.append('Sound Blaster FM music')
    print('patched %s: %s' % (game_dir, ', '.join(done)))


if __name__ == '__main__':
    main()
