#!/usr/bin/env python3
"""
Control patcher for Azrael's Tear (GOG release, R.EXE, DOS/4GW LE executable).

Patches:
  1. WASD movement: W/A/S/D are rewritten into Up/Left/Down/Right arrow key
     events inside the game's own key dispatcher, *after* text entry has been
     handled. So they behave exactly like the arrow keys everywhere (walking,
     turning, Shift to run, W/S scrolling conversation choices) while typing
     names still produces ordinary letters.
     Two more keys (default Q/E) are rewritten into the game's built-in but
     undocumented sidestep keys ',' and '.'. With --strafe, A/D sidestep
     instead of turning.
     When Q is taken for movement, F10 takes over Q's old job of opening the
     load/save/options box (F10 is otherwise the mouse-inversion toggle, which
     the mouse fix below makes unnecessary).
  2. Mouse look: the game already has an "invert vertical mouse" flag,
     toggled by the undocumented F10 key, which defaults to *inverted*.
     This patch flips the default so mouse look is non-inverted. F10 still
     toggles it at runtime unless F10 was repurposed (see above).

Usage:
  python3 azrael_patch.py path/to/R.EXE [--strafe] [--keys WASDQE]
                                         [--no-wasd] [--no-mouse-fix]
  python3 azrael_patch.py path/to/R.EXE --restore

A pristine copy is kept as R.EXE.orig next to the executable; re-running the
patcher always starts from that copy, so you can change options freely.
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


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('exe', help='path to R.EXE')
    ap.add_argument('--keys', default='WASDQE',
                    help='letters for forward/left/back/right[/strafe-left/strafe-right] '
                         '(4 or 6, physical key positions, US labels); default WASDQE, '
                         'e.g. ESDFWR')
    ap.add_argument('--strafe', action='store_true',
                    help='left/right keys sidestep instead of turning')
    ap.add_argument('--no-wasd', action='store_true', help='skip the movement key patch')
    ap.add_argument('--no-mouse-fix', action='store_true', help='skip the mouse look patch')
    ap.add_argument('--restore', action='store_true', help='restore the original R.EXE and exit')
    ap.add_argument('--force', action='store_true', help='allow keys the game already uses')
    args = ap.parse_args()

    exe = args.exe
    backup = exe + '.orig'

    if args.restore:
        if not os.path.exists(backup):
            raise SystemExit('no backup %s found' % backup)
        shutil.copyfile(backup, exe)
        print('restored', exe)
        return

    keys = args.keys.lower()
    if (len(keys) not in (4, 6) or any(k not in SCANCODES for k in keys)
            or len(set(keys)) != len(keys)):
        raise SystemExit('--keys needs 4 or 6 distinct letters, e.g. WASDQE or ESDFWR')
    # Q's function moves to F10, so Q itself is free to use
    f10_box = not args.no_wasd and 'q' in keys
    clash = [k for k in keys if k in GAME_LETTERS and not (k == 'q' and f10_box)]
    if clash and not args.force and not args.no_wasd:
        raise SystemExit('key(s) %s are used by the game (%s); use --force to override'
                         % (', '.join(clash), ', '.join(GAME_LETTERS[k] for k in clash)))
    sc = [SCANCODES[k] for k in keys]
    mapping = [(sc[0], UP), (sc[2], DOWN),
               (sc[1], STRAFE_L if args.strafe else LEFT),
               (sc[3], STRAFE_R if args.strafe else RIGHT)]
    if len(sc) == 6:
        mapping += [(sc[4], STRAFE_L), (sc[5], STRAFE_R)]
    if f10_box:
        mapping.append((SC_F10, KEY_Q))

    source = backup if os.path.exists(backup) else exe
    data = open(source, 'rb').read()
    patched = build(data, mapping, not args.no_wasd, not args.no_mouse_fix)

    if not os.path.exists(backup):
        shutil.copyfile(exe, backup)
        print('backup written to', backup)
    with open(exe, 'wb') as f:
        f.write(patched)

    done = []
    if not args.no_wasd:
        k = args.keys.upper()
        done.append('%s movement (%s %s)' % (k[:4], k[1] + k[3], 'strafe' if args.strafe else 'turn'))
        if len(k) == 6:
            done.append('%s strafe' % k[4:])
        if f10_box:
            done.append('F10 opens the load/save box')
    if not args.no_mouse_fix:
        done.append('non-inverted mouse look' + ('' if f10_box else ' (F10 toggles)'))
    elif f10_box:
        done.append('note: mouse look stays inverted and F10 no longer toggles it')
    print('patched %s: %s' % (exe, ', '.join(done) or 'nothing (restored original)'))


if __name__ == '__main__':
    main()
