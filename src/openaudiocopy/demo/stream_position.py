"""Where the simulated drive without accurate stream begins each command.

Such a drive returns the audio it was asked for, begun some stereo frames
early or late. The distances are authored, not random, so that every run
issues the same commands and delivers the same audio.
"""

# Stereo frames from a command's address to where its audio begins, for
# successive commands of a connection. Negative is earlier on the disc.
#
# The sixteen distances add up to zero. A reader that takes its position from
# the mean of sixteen successive commands therefore arrives at the address
# itself, and the audio it delivers is the album's own.
START_SHIFT_FRAMES = (0, 23, -17, 5, -31, 12, 40, -8, -26, 19, -3, 33, -38, 9, -14, -4)


def start_shift_frames(command: int) -> int:
    """Return how far from its address a connection's nth audio command begins."""
    return START_SHIFT_FRAMES[command % len(START_SHIFT_FRAMES)]
