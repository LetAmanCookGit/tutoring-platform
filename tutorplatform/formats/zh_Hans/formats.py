"""Chinese pages use the English formats, except that 上午/下午 is written before the time."""
from ..en.formats import *  # noqa: F401,F403

DATETIME_FORMAT = SHORT_DATETIME_FORMAT = "d-m-Y A g:i"
TIME_FORMAT = "A g:i"
