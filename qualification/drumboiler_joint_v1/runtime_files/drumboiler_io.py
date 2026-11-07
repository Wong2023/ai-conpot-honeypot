"""Drum profile wire maps. All float32 words use network byte/word order."""

import struct
from .drumboiler_contract import ACTUATORS, SENSORS, TARGETS


def mode_commands(mask, selected=7):
    if mask & ~7:
        raise ValueError("unknown mode bit")
    return [
        ("mode", k, "AUTO" if mask & (1 << i) else "MANUAL")
        for i, k in enumerate(ACTUATORS)
        if selected & (1 << i)
    ]


def releases(mask):
    if mask & ~15:
        raise ValueError("unknown override bit")
    return [("release", k, None) for i, k in enumerate(SENSORS) if mask & (1 << i)]


def db_image(view):
    image = bytearray(64)
    struct.pack_into(">ffff", image, 0, *(view["reported"][k] for k in SENSORS))
    struct.pack_into(">fff", image, 16, *(view["commands"][k] for k in ACTUATORS))
    struct.pack_into(">fff", image, 28, *(view["setpoints"][k] for k in TARGETS))
    image[40] = sum(
        (1 << i) for i, k in enumerate(ACTUATORS) if view["modes"][k] == "AUTO"
    )
    image[41] = view["override_mask"]
    struct.pack_into(">I", image, 44, 1)
    struct.pack_into(">d", image, 48, view["simulation"]["time"])
    return image


def db_write(offset, raw, bit_mask=None):
    if not raw or offset < 0 or offset + len(raw) > 64:
        raise ValueError("invalid DB span")
    commands, cursor = [], offset
    while cursor < offset + len(raw):
        position = cursor - offset
        if cursor in range(0, 40, 4):
            if position + 4 > len(raw) or (
                bit_mask is not None
                and any(b != 255 for b in bit_mask[position : position + 4])
            ):
                raise ValueError("float writes require all four bytes")
            value = struct.unpack(">f", raw[position : position + 4])[0]
            if cursor < 16:
                commands.append(("override", SENSORS[cursor // 4], value))
            elif cursor < 28:
                commands.append(("command", ACTUATORS[(cursor - 16) // 4], value))
            else:
                commands.append(("setpoint", TARGETS[(cursor - 28) // 4], value))
            cursor += 4
        elif cursor == 40:
            selected = bit_mask[position] if bit_mask is not None else 255
            if bit_mask is not None and selected & ~7:
                raise ValueError("reserved mode bit")
            commands.extend(mode_commands(raw[position], selected))
            cursor += 1
        elif cursor == 42:
            selected = bit_mask[position] if bit_mask is not None else 255
            if bit_mask is not None and selected & ~15:
                raise ValueError("reserved release bit")
            commands.extend(releases(raw[position] & selected))
            cursor += 1
        else:
            raise PermissionError("read-only or unaligned DB field")
    return commands


def holding_image(view):
    image = db_image(view)
    return (
        bytes(image[16:40])
        + struct.pack(">HHHH", image[40], image[41], 0, 0)
        + bytes(image[0:16])
    )


def holding_write(address, raw):
    offset = (address - 40001) * 2
    cursor, commands = 0, []
    while cursor < len(raw):
        at = offset + cursor
        if at in range(0, 24, 4) or at in range(32, 48, 4):
            if cursor + 4 > len(raw):
                raise ValueError("float writes require two registers")
            db_offset = at + 16 if at < 24 else at - 32
            commands.extend(db_write(db_offset, raw[cursor : cursor + 4]))
            cursor += 4
        elif at in (24, 28):
            if cursor + 2 > len(raw):
                raise ValueError("incomplete control register")
            mask = struct.unpack(">H", raw[cursor : cursor + 2])[0]
            commands.extend(mode_commands(mask) if at == 24 else releases(mask))
            cursor += 2
        else:
            raise PermissionError("read-only or unaligned control register")
    return commands


def modbus(unit, pdu, plant, context=None, request_snapshot=None):
    fc = pdu[0]
    if unit not in (1, 2) or fc not in (1, 3, 4, 5, 6, 15, 16):
        return None
    if len(pdu) < 5:
        return bytes([fc | 128, 3])
    address, count = struct.unpack(">HH", pdu[1:5])
    try:
        if unit == 1 and fc == 4:
            base = address if address < 8 else address - 30001
            if not (0 <= base < 8):
                return None
            if not 1 <= count <= 8 or base + count > 8:
                raise PermissionError
            if len(pdu) != 5:
                raise ValueError
            view = plant.load_permanent_state()
            data = db_image(view)[base * 2 : (base + count) * 2]
            if request_snapshot is not None:
                request_snapshot["plant_state"] = view
            return bytes([fc, len(data)]) + data
        if unit == 2 and fc in (3, 6, 16):
            if not 40001 <= address <= 40024:
                return None
            quantity = 1 if fc == 6 else count
            if not 1 <= quantity <= 24 or address + quantity > 40025:
                raise PermissionError
            if fc == 3:
                if len(pdu) != 5:
                    raise ValueError
                data = holding_image(plant.load_permanent_state())[
                    (address - 40001) * 2 : (address - 40001 + count) * 2
                ]
                return bytes([fc, len(data)]) + data
            if fc == 6:
                if len(pdu) != 5:
                    raise ValueError
                raw = pdu[3:5]
            else:
                if len(pdu) != 6 + 2 * count or pdu[5] != 2 * count:
                    raise ValueError
                raw = pdu[6:]
            plant._apply(holding_write(address, raw), context)
            return pdu[:5]
        if unit == 1 and fc in (1, 5, 15):
            if address >= 3:
                return None
            quantity = 1 if fc == 5 else count
            if not 1 <= quantity <= 3 or address + quantity > 3:
                raise PermissionError
            if fc == 1:
                if len(pdu) != 5:
                    raise ValueError
                view = plant.load_permanent_state()
                bits = sum(
                    int(view["modes"][ACTUATORS[address + i]] == "AUTO") << i
                    for i in range(count)
                )
                return bytes([1, 1, bits])
            if fc == 5:
                if len(pdu) != 5 or count not in (0, 65280):
                    raise ValueError
                bits = int(count == 65280)
            else:
                if len(pdu) != 7 or pdu[5] != 1:
                    raise ValueError
                bits = pdu[6]
            plant._apply(
                [
                    (
                        "mode",
                        ACTUATORS[address + i],
                        "AUTO" if bits & (1 << i) else "MANUAL",
                    )
                    for i in range(quantity)
                ],
                context,
            )
            return pdu[:5]
        return None
    except PermissionError:
        return bytes([fc | 128, 2])
    except (ValueError, IndexError, struct.error):
        return bytes([fc | 128, 3])
