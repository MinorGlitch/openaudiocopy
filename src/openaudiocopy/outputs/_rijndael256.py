"""Rijndael's 256-bit block/key variant, used only by the EAC log checksum.

This is not AES: its state has eight columns and row shifts 0, 1, 3, 4.
Keep the narrow compatibility primitive separate from report framing.
"""

_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76"
    "ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d83115"
    "04c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f84"
    "53d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa8"
    "51a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d1973"
    "60814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479"
    "e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a"
    "703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df"
    "8ca1890dbfe6426841992d0fb054bb16"
)


def _double(value: int) -> int:
    """Multiply by x in GF(2^8), modulo x^8 + x^4 + x^3 + x + 1."""
    return ((value << 1) ^ (0x11B if value & 0x80 else 0)) & 0xFF


def expand_key(key: bytes) -> tuple[bytes, ...]:
    """Return the initial key and fourteen 32-byte round keys."""
    if len(key) != 32:
        raise ValueError("Rijndael-256 requires a 32-byte key")

    words = [key[start : start + 4] for start in range(0, 32, 4)]
    round_constant = 1
    for index in range(8, 120):
        previous = words[-1]
        if index % 8 == 0:
            previous = previous[1:] + previous[:1]
            previous = bytes(_SBOX[value] for value in previous)
            previous = bytes((previous[0] ^ round_constant,)) + previous[1:]
            round_constant = _double(round_constant)
        elif index % 8 == 4:
            previous = bytes(_SBOX[value] for value in previous)
        words.append(bytes(a ^ b for a, b in zip(words[-8], previous, strict=True)))

    return tuple(b"".join(words[start : start + 8]) for start in range(0, 120, 8))


def encrypt_block(block: bytes, round_keys: tuple[bytes, ...]) -> bytes:
    """Encrypt one column-major 32-byte state with an expanded 256-bit key."""
    if len(block) != 32 or len(round_keys) != 15:
        raise ValueError("Rijndael-256 requires one block and fifteen round keys")

    state = bytearray(a ^ b for a, b in zip(block, round_keys[0], strict=True))
    for number, key in enumerate(round_keys[1:], start=1):
        state = bytearray(
            _SBOX[state[4 * ((column + shift) % 8) + row]]
            for column in range(8)
            for row, shift in enumerate((0, 1, 3, 4))
        )
        if number != 14:
            for start in range(0, 32, 4):
                a, b, c, d = state[start : start + 4]
                combined = a ^ b ^ c ^ d
                state[start] = a ^ combined ^ _double(a ^ b)
                state[start + 1] = b ^ combined ^ _double(b ^ c)
                state[start + 2] = c ^ combined ^ _double(c ^ d)
                state[start + 3] = d ^ combined ^ _double(d ^ a)

        for index, value in enumerate(key):
            state[index] ^= value

    return bytes(state)
