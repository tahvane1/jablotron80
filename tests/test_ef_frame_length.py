"""The EF frame (JA-82Y GSM communicator) is 11 bytes long, not 10.

The only EF frame ever reported (issue #4) is ``ef 42 00 00 00 00 00 00 00 1b ff``: header, 8 data bytes,
CRC, terminator. Its CRC is valid, so it is a complete frame. With the length table at 10 it was always
rejected as "Invalid message of type GSMSettings".
"""

import logging

import custom_components.jablotron80.jablotron as jablotron

Message = jablotron.JablotronMessage
REPORTED = bytearray.fromhex("ef 42 00 00 00 00 00 00 00 1b ff")


def test_reported_ef_frame_is_accepted(caplog):
    with caplog.at_level(logging.DEBUG, logger=jablotron.LOGGER.name):
        kind = Message.get_message_type_from_record(REPORTED, REPORTED.hex(" "))
    assert kind == Message.TYPE_GSM_SETTINGS
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_ef_length_matches_the_reported_frame():
    assert len(REPORTED) == 11
    assert Message.check_crc(bytes(REPORTED))
    assert Message.get_length(Message.TYPE_GSM_SETTINGS, REPORTED) == 11
