"""Read the FourSemi chip identity through Audiocom's I2C bridge."""
import socket

CHIP_ID_QUERY = bytes.fromhex("61636f6d6263f0d0030000000000f3d1000000000000")


def read_chip_id(ip):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as bridge:
            bridge.settimeout(0.6)
            bridge.connect((ip, 19998))
            bridge.send(CHIP_ID_QUERY)
            response = bridge.recv(64)
    except OSError:
        return None
    if (len(response) == 22 and response[:9] == CHIP_ID_QUERY[:9]
            and response[13:16] == bytes.fromhex("03f3d1")):
        return int.from_bytes(response[16:18], "big")
    return None
